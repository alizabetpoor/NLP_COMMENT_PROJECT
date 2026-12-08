"""Bounded title scheduling, progress, manual URLs, and crawler orchestration."""
import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import crawler_config as defaults
from crawler.ajax_pagination import crawl_movie
from crawler.checkpoint import CheckpointError, CheckpointStore, atomic_write_json
from crawler.discovery import discover
from crawler.http_client import CrawlStopped, HttpClient, RequestPacer, validate_url
from crawler.logger import configure_logging
from crawler.storage import CommentStore, RunLock, StorageError
from crawler.url_resolver import MovieJob, canonicalize, imdb_id_from_url, resolve_url

log = logging.getLogger("digimoviez")


class Progress:
    def __init__(self):
        self.lock = threading.Lock()
        self.ajax = 0
        self.active = set()
        self.results = {"completed": [], "failed": [], "paused": [], "skipped": []}

    def ajax_requested(self):
        with self.lock:
            self.ajax += 1

    def snapshot(self):
        with self.lock:
            return {"ajax_pages_requested": self.ajax, "active_urls": sorted(self.active),
                    **{key + "_urls": list(value) for key, value in self.results.items()}}


def read_page_urls(cfg=defaults):
    urls = []
    for line in cfg.URLS_FILE.read_text(encoding="utf-8-sig").splitlines():
        url = line.strip()
        if not url or url.startswith("#"):
            continue
        try:
            validate_url(url, cfg)
        except ValueError as exc:
            log.warning("Skipping manual URL: %s", exc)
            continue
        urls.append(url)
    return list(dict.fromkeys(urls))


def deduplicate_jobs(jobs):
    seen_urls, seen_imdb, result = set(), set(), []
    for job in jobs:
        duplicate = job.canonical_url in seen_urls or (job.imdb_id and job.imdb_id in seen_imdb)
        seen_urls.add(job.canonical_url)
        if job.imdb_id:
            seen_imdb.add(job.imdb_id)
        if not duplicate:
            result.append(job)
    return result


def run_jobs(jobs, store, checkpoints, cfg=defaults, pacer=None, client_factory=None):
    stop = pacer.stop if pacer else threading.Event()
    pacer = pacer or RequestPacer(cfg, stop)
    client_factory = client_factory or (lambda: HttpClient(pacer, cfg))
    metrics = Progress()
    remaining = []
    for job in deduplicate_jobs(jobs):
        if checkpoints.get(job.canonical_url).get("completed") and not cfg.RECRAWL_COMPLETED:
            metrics.results["skipped"].append(job.canonical_url)
        else:
            remaining.append(job)
    log.info("Sources: %d | Already completed: %d | Remaining: %d | Workers: %d",
             len(jobs), len(metrics.results["skipped"]), len(remaining), cfg.MAX_WORKERS)

    def worker(job):
        client = None
        url = job.canonical_url
        with metrics.lock:
            metrics.active.add(url)
        try:
            client = client_factory()
            status = crawl_movie(job, client, store, checkpoints, stop, metrics, cfg)
        except CrawlStopped:
            status = "paused"
        except Exception as exc:
            status = "failed"
            log.exception("Title failed: %s", url)
            if isinstance(exc, (PermissionError, StorageError, CheckpointError)):
                stop.set()
            try:
                checkpoints.update(url, status="failed", error=str(exc), comments_collected=store.source_count(url))
            except Exception:
                stop.set()
                log.exception("Checkpoint write failed; stopping all workers")
        finally:
            if client:
                client.close()
            with metrics.lock:
                metrics.active.discard(url)
        with metrics.lock:
            metrics.results[status].append(url)

    iterator = iter(remaining)
    pending = set()
    executor = ThreadPoolExecutor(max_workers=cfg.MAX_WORKERS, thread_name_prefix="Movie")
    try:
        def fill():
            while len(pending) < cfg.MAX_WORKERS and not stop.is_set() and not store.at_limit():
                job = next(iterator, None)
                if job is None:
                    break
                pending.add(executor.submit(worker, job))
        fill()
        next_report = time.monotonic() + cfg.PROGRESS_INTERVAL_SECONDS
        while pending:
            done, _ = wait(pending, timeout=max(0, next_report - time.monotonic()), return_when=FIRST_COMPLETED)
            pending.difference_update(done)
            for future in done:
                future.result()
            if time.monotonic() >= next_report:
                snapshot = metrics.snapshot()
                active = {url: store.source_count(url) for url in snapshot["active_urls"]}
                log.info("Committed: %s | Completed: %d | Failed: %d | Active committed totals: %s",
                         store.snapshot(), len(snapshot["completed_urls"]), len(snapshot["failed_urls"]), active)
                next_report = time.monotonic() + cfg.PROGRESS_INTERVAL_SECONDS
            fill()
    except KeyboardInterrupt:
        log.warning("Interrupted; waiting for in-flight requests and durable commits")
        stop.set()
    finally:
        executor.shutdown(wait=True, cancel_futures=True)
    with metrics.lock:
        classified = {url for urls in metrics.results.values() for url in urls}
        # Include both undispatched jobs and futures cancelled before starting.
        metrics.results["paused"].extend(job.canonical_url for job in remaining if job.canonical_url not in classified)
    return {**metrics.snapshot(), **store.snapshot(), "stopped": stop.is_set()}


def run(cfg=defaults):
    defaults.validate(cfg)
    started = time.monotonic()
    with RunLock(cfg.RUN_LOCK_FILE):
        configure_logging(cfg)
        log.info("DIGIMOVIEZ PARALLEL CRAWLER | Mode: %s | Workers: %d", cfg.CRAWL_MODE, cfg.MAX_WORKERS)
        checkpoints = CheckpointStore(cfg.STATE_FILE, cfg)
        store = CommentStore(cfg.OUTPUT_FILE, cfg)
        pacer = RequestPacer(cfg)
        jobs, failures, discovered = [], [], []
        try:
            if not store.at_limit():
                client = HttpClient(pacer, cfg)
                try:
                    if cfg.CRAWL_MODE in {"discovery", "both"}:
                        discovered, failures = discover(client, cfg)
                        jobs.extend(discovered)
                    if cfg.CRAWL_MODE in {"manual", "both"} and not pacer.stop.is_set():
                        for url in read_page_urls(cfg):
                            try:
                                if imdb_id_from_url(url, cfg):
                                    jobs.append(resolve_url(client, url, cfg=cfg))
                                else:
                                    canonical = canonicalize(url, cfg)
                                    if checkpoints.get(canonical).get("completed") and not cfg.RECRAWL_COMPLETED:
                                        jobs.append(MovieJob(canonical, lookup_url=url))
                                    elif canonical in {job.canonical_url for job in jobs}:
                                        continue
                                    else:
                                        jobs.append(resolve_url(client, url, cfg=cfg))
                            except (CrawlStopped, PermissionError) as exc:
                                failures.append({"lookup_url": url, "error": str(exc)})
                                pacer.stop.set()
                                log.error("URL preparation stopped: %s", exc)
                                break
                            except Exception as exc:
                                failures.append({"lookup_url": url, "error": str(exc)})
                                log.warning("Manual lookup failed %s: %s", url, exc)
                finally:
                    client.close()
            jobs = deduplicate_jobs(jobs)
            if cfg.CRAWL_MODE in {"discovery", "both"}:
                atomic_write_json(cfg.DISCOVERY_METADATA_FILE,
                                  {"jobs": [job.metadata() for job in discovered], "failures": failures})
            summary = run_jobs(jobs, store, checkpoints, cfg, pacer)
            summary.update(discovered_urls=len(discovered), scheduled_urls=len(jobs), discovery_failures=failures,
                           elapsed_seconds=round(time.monotonic() - started, 2), output_path=str(cfg.OUTPUT_FILE))
            log.info("FINAL SUMMARY: %s", summary)
            return summary
        finally:
            store.close()
