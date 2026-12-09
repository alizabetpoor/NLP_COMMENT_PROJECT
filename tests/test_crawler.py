"""Offline crawler tests. Every file is temporary; all HTTP is mocked."""
import csv
import json
import logging
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
import crawler_config
from crawler.ajax_pagination import ajax_parameters, crawl_movie, initial_pagination
from crawler.checkpoint import CheckpointError, CheckpointStore, atomic_write_json
from crawler.comment_extractor import fallback_id, parse_comments
from crawler.discovery import discover, extract_entries, pagination_links
from crawler.http_client import CrawlStopped, HttpClient, RequestPacer, retry_after_seconds, validate_url
from crawler.parallel_runner import Progress, deduplicate_jobs, read_page_urls, run, run_jobs
from crawler.storage import CommentStore, RunLock, StorageError
from crawler.url_resolver import MovieJob, canonicalize, imdb_id_from_url, resolve_url

SITE = "https://digimoviez.com/"


def response(url, text="", status=200, headers=None):
    result = requests.Response()
    result.url, result.status_code = url, status
    result._content = text.encode("utf-8")
    result._content_consumed = True
    result.encoding = "utf-8"
    result.headers.update(headers or {})
    return result


def comment(identity="comment-1", text="متن فارسی"):
    return f'<li class="comment" id="{identity}"><a>AUTHOR</a><div class="inner_comment_toggle"><p>{text}</p></div></li>'


def page(body="", number=None):
    button = "" if number is None else f'<button id="ajaxLoadMoreComments" data-page="{number}" data-pid="42"></button>'
    return f'<div id="comments"><ul>{body}</ul></div>{button}'


def listing(ids, next_link=""):
    return "".join(f'<div class="loop_item_list"><a title="Title {i}" href="/?findmovie={i}">Cover</a>'
                   f'<a href="/?findmovie={i}">Title</a><a href="https://imdb.com/title/{i}">IMDb</a></div>' for i in ids) + next_link


class ScriptClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        result = self.replies.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        self.closed = True


class CrawlerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cfg = SimpleNamespace(**{key: value for key, value in vars(crawler_config).items() if key.isupper()})
        self.cfg.PROJECT_ROOT = root
        for key, value in {"URLS_FILE": "urls.txt", "OUTPUT_FILE": "comments.csv", "STATE_FILE": "state.json",
                           "DISCOVERY_METADATA_FILE": "discovery.json", "RUN_LOCK_FILE": "crawler.lock",
                           "LOG_FILE": "logs/crawler.log", "LOGS_DIR": "logs"}.items():
            setattr(self.cfg, key, root / value)
        self.cfg.REQUEST_DELAY_MIN_SECONDS = self.cfg.REQUEST_DELAY_MAX_SECONDS = 0
        self.cfg.GLOBAL_MIN_REQUEST_INTERVAL_SECONDS = 0
        self.cfg.RETRY_BACKOFF_SECONDS = self.cfg.RETRY_JITTER_SECONDS = 0
        self.cfg.CONSOLE_LOG_LEVEL = "CRITICAL"
        self.network = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected live network request"))
        self.network.start()
        self.addCleanup(self.network.stop)
        log = logging.getLogger("digimoviez")
        log.addHandler(logging.NullHandler())
        log.propagate = False
        self.addCleanup(self.close_logs)

    def close_logs(self):
        logger = logging.getLogger("digimoviez")
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)

    def store(self):
        result = CommentStore(self.cfg.OUTPUT_FILE, self.cfg)
        self.addCleanup(result.close)
        return result

    def checkpoint(self):
        return CheckpointStore(self.cfg.STATE_FILE, self.cfg)

    def crawl(self, client, store=None, checkpoint=None):
        return crawl_movie(MovieJob(SITE + "movie/"), client, store or self.store(), checkpoint or self.checkpoint(),
                           threading.Event(), Progress(), self.cfg)


class DiscoveryTests(CrawlerCase):
    def test_category_direct_links_and_imdb_metadata(self):
        html = '''<div class="item_def_loop">
          <div class="cover"><div class="inner_cover"><a title="Only Murders" href="/serie/only-murders-in-the-building/"><img></a></div></div>
          <div class="meta_loop"><div class="title_h"><h2><a href="/serie/only-murders-in-the-building/">Only Murders</a></h2></div>
            <a class="imdb_rate_logo" href="https://www.imdb.com/title/tt12851524">IMDb</a>
            <a href="/actor/selena-gomez/">Actor</a><a href="/series-genre/drama/">Genre</a>
            <a href="/country/us/">Country</a><a href="https://dl.example/trailer.mp4">Trailer</a>
            <div class="read_more"><a href="/serie/only-murders-in-the-building/">Continue</a></div>
          </div></div>'''
        self.assertEqual(extract_entries(html, SITE, self.cfg), [{
            "title": "Only Murders", "imdb_id": "tt12851524",
            "lookup_url": SITE + "serie/only-murders-in-the-building/"}])

    def test_custom_list_direct_cover_link_and_plain_heading(self):
        html = '''<div class="loop_item_list"><div class="cover">
          <a title="Shawshank 1994" href="/the-shawshank-redemption-1994/"></a></div>
          <div class="meta_loop_list"><h2>The Shawshank Redemption</h2>
          <a class="imdb_rate_logo" href="https://www.imdb.com/title/tt0111161">IMDb</a>
          <a href="/director/frank-darabont/">Director</a></div></div>'''
        entries = extract_entries(html, SITE, self.cfg)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["lookup_url"], SITE + "the-shawshank-redemption-1994/")
        self.assertEqual(entries[0]["imdb_id"], "tt0111161")
        self.assertEqual(entries[0]["title"], "Shawshank 1994")

    def test_direct_links_work_without_imdb_and_use_heading_fallback(self):
        html = ''.join(f'<div class="loop_item_list"><div class="cover"><a href="/movie-{i}/"></a></div>'
                       f'<div class="meta_loop_list"><h2>Movie {i}</h2></div></div>' for i in range(2))
        entries = extract_entries(html, SITE, self.cfg)
        self.assertEqual(len(entries), 2)
        self.assertEqual([entry["imdb_id"] for entry in entries], ["", ""])
        self.assertEqual(entries[1]["title"], "Movie 1")

    def test_direct_candidates_reject_external_and_navigation_destinations(self):
        links = ["https://evil.test/movie/", "https://imdb.com/title/tt1/", "/actor/person/", "/country/us/",
                 "/series-genre/drama/", "/category/drama/", "/list/123/", "/wp-content/poster.jpg", "/?findmovie=bad"]
        html = '<div class="item_def_loop"><div class="cover">' + ''.join(f'<a href="{url}">Title</a>' for url in links) + '</div></div>'
        self.assertEqual(extract_entries(html, SITE, self.cfg), [])

    def test_direct_entry_keeps_imdb_id_through_resolution(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + "category/drama/"]
        html = '<div class="item_def_loop"><div class="cover"><a href="/movie/">Movie</a></div><a href="https://www.imdb.com/title/tt123/">IMDb</a></div>'
        client = ScriptClient([response(self.cfg.DISCOVERY_SOURCE_URLS[0], html), response(SITE + "movie/", page())])
        jobs, failures = discover(client, self.cfg)
        self.assertFalse(failures)
        self.assertEqual(jobs[0].imdb_id, "tt123")
        self.assertEqual([call[1] for call in client.calls], [self.cfg.DISCOVERY_SOURCE_URLS[0], SITE + "movie/"])

    def test_direct_pages_without_imdb_do_not_share_fingerprint(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + "category/drama/"]
        def direct(i):
            return f'<div class="item_def_loop"><div class="cover"><a href="/movie-{i}/">Movie</a></div></div>'
        first = direct(1) + '<a class="page-numbers" href="/category/drama/page/2/">Next</a>'
        second = direct(2) + '<a class="page-numbers" href="/category/drama/page/3/">Next</a>'
        client = ScriptClient([response(self.cfg.DISCOVERY_SOURCE_URLS[0], first), response(SITE + "movie-1/", page()),
                               response(SITE + "category/drama/page/2/", second), response(SITE + "movie-2/", page()),
                               response(SITE + "category/drama/page/3/", second)])
        jobs, failures = discover(client, self.cfg)
        self.assertFalse(failures)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(len(client.calls), 5)

    def test_lookup_and_direct_layouts_deduplicate_across_sources(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + 'top/', SITE + 'category/drama/']
        direct = '<div class="item_def_loop"><div class="cover"><a href="/movie/">Movie</a></div><a href="https://www.imdb.com/title/tt1/">IMDb</a></div>'
        client = ScriptClient([response(SITE + 'top/', listing(['tt1'])), response(SITE + 'movie/', page()),
                               response(SITE + 'category/drama/', direct)])
        jobs, failures = discover(client, self.cfg)
        self.assertFalse(failures)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(client.calls), 3)

    def test_percent_encoded_category_pagination_matches_decoded_path(self):
        source = SITE + 'category/%d9%85%db%8c%d9%86%db%8c/'
        upper = SITE + 'category/%D9%85%DB%8C%D9%86%DB%8C/'
        html = f'<a class="page-numbers" href="{upper}page/2/">2</a><a class="page-numbers" href="/category/other/page/2/">Wrong</a>'
        self.assertEqual(pagination_links(html, upper, source, self.cfg), [upper + 'page/2/'])

    def test_equivalent_encoding_does_not_visit_first_page_twice(self):
        source = SITE + 'category/%d9%85%db%8c%d9%86%db%8c/'
        upper = SITE + 'category/%D9%85%DB%8C%D9%86%DB%8C/'
        self.cfg.DISCOVERY_SOURCE_URLS = [source]
        html = listing(['tt1']) + f'<a class="page-numbers" href="{upper}">1</a>'
        client = ScriptClient([response(upper, html), response(SITE + 'movie/', page())])
        jobs, failures = discover(client, self.cfg)
        self.assertEqual(len(jobs), 1)
        self.assertFalse(failures)
        self.assertEqual(len(client.calls), 2)

    def test_extract_deduplicates_anchors_and_ignores_external_links(self):
        entries = extract_entries(listing(["tt0903747", "tt12345"]), SITE, self.cfg)
        self.assertEqual([e["imdb_id"] for e in entries], ["tt0903747", "tt12345"])
        self.assertEqual(entries[0]["title"], "Title tt0903747")
        html = '<div class="loop_item_list"><a href="https://evil.test/?findmovie=tt123">bad</a></div>'
        self.assertEqual(extract_entries(html, SITE, self.cfg), [])

    def test_imdb_id_validation(self):
        self.assertEqual(imdb_id_from_url(SITE + "?findmovie=tt0903747", self.cfg), "tt0903747")
        for query in ("movie", "tt12x", "", "tt1/evil"):
            self.assertEqual(imdb_id_from_url(SITE + "?findmovie=" + query, self.cfg), "")

    def test_resolve_final_redirect_url_and_metadata(self):
        url = SITE + "serie/breaking-bad-1/"
        client = ScriptClient([response(url, page())])
        job = resolve_url(client, SITE + "?findmovie=tt0903747", "Breaking Bad", self.cfg)
        self.assertEqual(job, MovieJob(url, "Breaking Bad", "tt0903747", SITE + "?findmovie=tt0903747"))

    def test_canonical_and_og_resolution(self):
        for tag in ('<link rel="canonical" href="/movie/">', '<meta property="og:url" content="/movie/">'):
            client = ScriptClient([response(SITE + "?findmovie=tt1", tag + page())])
            self.assertEqual(resolve_url(client, SITE + "?findmovie=tt1", cfg=self.cfg).canonical_url, SITE + "movie/")

    def test_resolution_rejects_unresolved_external_and_challenge(self):
        cases = [(SITE + "?findmovie=tt1", page()), ("https://imdb.com/title/tt1/", page()),
                 (SITE + "movie/", "<h1>Challenge</h1>"),
                 (SITE + "movie/", '<link rel="canonical" href="https://evil.test/movie/">' + page())]
        for url, html in cases:
            with self.subTest(url=url, html=html), self.assertRaises(ValueError):
                resolve_url(ScriptClient([response(url, html)]), SITE + "?findmovie=tt1", cfg=self.cfg)

    def test_discovery_failure_continues_and_canonical_dedup(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + "top/"]
        client = ScriptClient([response(SITE + "top/", listing(["tt1", "tt2", "tt3"])),
                               requests.Timeout("offline"), response(SITE + "same/", page()), response(SITE + "same/", page())])
        jobs, failures = discover(client, self.cfg)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(failures), 1)

    def test_pagination_restricts_listing_and_query(self):
        source = SITE + "top/?genre=drama"
        html = '<div class="pagination">' + "".join(f'<a href="{u}">Next</a>' for u in
            ["/top/page/2/?genre=drama", "/top/?genre=drama&paged=3", "/other/page/2/",
             "/top/?genre=comedy&paged=2", "https://evil.test/top/?genre=drama"]) + "</div>"
        self.assertEqual(len(pagination_links(html, source, source, self.cfg)), 2)

    def test_listing_pagination_and_repeated_page_detection(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + "top/"]
        first = listing(["tt1"], '<a rel="next" href="/top/page/2/">Next</a>')
        second = listing(["tt2"], '<a rel="next" href="/top/page/3/">Next</a>')
        repeated = listing(["tt2"], '<a rel="next" href="/top/page/4/">Next</a>')
        client = ScriptClient([response(SITE + "top/", first), response(SITE + "one/", page()),
                               response(SITE + "top/page/2/", second), response(SITE + "two/", page()),
                               response(SITE + "top/page/3/", repeated)])
        jobs, failures = discover(client, self.cfg)
        self.assertEqual(len(jobs), 2)
        self.assertFalse(failures)
        self.assertEqual(len(client.calls), 5)

    def test_listing_page_limit(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + "top/"]
        self.cfg.DISCOVERY_MAX_PAGES_PER_SOURCE = 1
        client = ScriptClient([response(SITE + "top/", listing(["tt1"], '<a rel="next" href="/top/page/2/">Next</a>')),
                               response(SITE + "one/", page())])
        self.assertEqual(len(discover(client, self.cfg)[0]), 1)
        self.assertEqual(len(client.calls), 2)

    def test_job_dedup_by_imdb_and_canonical(self):
        jobs = [MovieJob(SITE + "one/", imdb_id="tt1"), MovieJob(SITE + "two/", imdb_id="tt1"), MovieJob(SITE + "one/")]
        self.assertEqual(len(deduplicate_jobs(jobs)), 1)

    def test_discovery_access_denial_returns_partial_results(self):
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + "top/"]
        client = ScriptClient([response(SITE + "top/", listing(["tt1", "tt2"])),
                               response(SITE + "one/", page()), PermissionError("403 stop")])
        jobs, failures = discover(client, self.cfg)
        self.assertEqual(len(jobs), 1)
        self.assertIn("403", failures[0]["error"])

    def test_manual_urls_preserved_and_validated(self):
        self.cfg.URLS_FILE.write_text(f'# note\n{SITE}movie/\n{SITE}movie/\nhttps://evil.test/\n', encoding="utf-8")
        self.assertEqual(read_page_urls(self.cfg), [SITE + "movie/"])
        self.assertEqual(canonicalize("http://www.digimoviez.com/movie#fragment", self.cfg), SITE + "movie/")


class ExtractionPaginationTests(CrawlerCase):
    def test_extract_text_not_metadata_and_preserve_breaks(self):
        parsed = parse_comments(comment(text="سلام<br>دنیا"), SITE + "movie/", self.cfg)
        self.assertEqual(parsed, [("comment-1", "سلام\nدنیا")])

    def test_nested_reply_not_attributed_to_parent(self):
        html = '<li class="comment" id="parent"><ul>' + comment("child") + '</ul></li>'
        self.assertEqual([i for i, t in parse_comments(html, SITE, self.cfg)], ["child"])

    def test_configured_container_scopes_initial_extraction(self):
        html = comment("outside") + page(comment("inside"))
        self.assertEqual([i for i, t in parse_comments(html, SITE, self.cfg)], ["inside"])

    def test_missing_id_hash_and_persian_filter(self):
        first = parse_comments(comment("", "سلام دنیا"), SITE + "one/", self.cfg)[0][0]
        second = parse_comments(comment("", "سلام دنیا"), SITE + "two/", self.cfg)[0][0]
        self.assertNotEqual(first, second)
        self.assertEqual(fallback_id(SITE, "سلام  دنیا"), fallback_id(SITE, "سلام\nدنیا"))
        self.assertFalse(parse_comments(comment(text="English only"), SITE, self.cfg))

    def test_initial_pagination_and_parameters(self):
        self.assertEqual(initial_pagination(page(number=47), self.cfg), ("42", 46))
        self.assertEqual(ajax_parameters("42", 46, self.cfg),
                         {"action": "load_more_comments", "post_id": "42", "cpage": 46, "sort": "newest"})
        self.assertIsNone(initial_pagination(page(), self.cfg))
        self.assertIsNone(initial_pagination('<button id="ajaxLoadMoreComments" hidden></button>', self.cfg))
        with self.assertRaises(ValueError):
            initial_pagination('<button id="ajaxLoadMoreComments" data-page="bad"></button>', self.cfg)

    def test_ajax_decrements_and_absent_button_in_fragment_is_supported(self):
        client = ScriptClient([response(SITE + "movie/", page(comment("initial"), 4)),
                               *[response(self.cfg.AJAX_URL, comment(str(i))) for i in (3, 2, 1)]])
        store, cp = self.store(), self.checkpoint()
        self.assertEqual(self.crawl(client, store, cp), "completed")
        self.assertEqual([call[2]["data"]["cpage"] for call in client.calls[1:]], [3, 2, 1])
        self.assertEqual(store.count, 4)
        self.assertTrue(cp.get(SITE + "movie/")["completed"])

    def test_no_button_completes_without_ajax(self):
        client = ScriptClient([response(SITE + "movie/", page(comment()))])
        self.assertEqual(self.crawl(client), "completed")
        self.assertEqual(len(client.calls), 1)

    def test_empty_ajax_completes_but_challenge_does_not(self):
        for html, error in [("", False), ("0", False), ("<h1>Access denied</h1>", True)]:
            with self.subTest(html=html):
                client = ScriptClient([response(SITE + "movie/", page(number=3)), response(self.cfg.AJAX_URL, html)])
                cp = self.checkpoint()
                if error:
                    with self.assertRaises(ValueError):
                        self.crawl(client, checkpoint=cp)
                    self.assertFalse(cp.get(SITE + "movie/")["completed"])
                else:
                    self.assertEqual(self.crawl(client, checkpoint=cp), "completed")
                # Reset only the test's temporary checkpoint for the next case.
                self.cfg.STATE_FILE.unlink(missing_ok=True)

    def test_duplicate_ajax_pauses_without_discarding_older_pages(self):
        client = ScriptClient([response(SITE + "movie/", page(comment(), 4)), response(self.cfg.AJAX_URL, comment())])
        cp = self.checkpoint()
        self.assertEqual(self.crawl(client, checkpoint=cp), "paused")
        self.assertEqual(cp.get(SITE + "movie/")["next_page"], 2)
        self.assertFalse(cp.get(SITE + "movie/")["completed"])

    def test_page_limit_remains_resumable(self):
        self.cfg.MAX_AJAX_PAGES_PER_MOVIE = 1
        client = ScriptClient([response(SITE + "movie/", page(number=4)), response(self.cfg.AJAX_URL, comment())])
        cp = self.checkpoint()
        self.assertEqual(self.crawl(client, checkpoint=cp), "paused")
        self.assertEqual(cp.get(SITE + "movie/")["next_page"], 2)

    def test_recrawl_completed_resets_old_cursor(self):
        cp = self.checkpoint()
        cp.update(SITE + "movie/", status="completed", post_id="42", next_page=0)
        self.cfg.RECRAWL_COMPLETED = True
        client = ScriptClient([response(SITE + "movie/", page(number=3)),
                               response(self.cfg.AJAX_URL, comment("2")), response(self.cfg.AJAX_URL, comment("1"))])
        self.assertEqual(self.crawl(client, checkpoint=cp), "completed")
        self.assertEqual([c[2]["data"]["cpage"] for c in client.calls[1:]], [2, 1])

    def test_changed_sort_restarts_cursor(self):
        cp = self.checkpoint()
        cp.update(SITE + "movie/", status="paused", post_id="42", next_page=1, sort="oldest")
        client = ScriptClient([response(SITE + "movie/", page(number=3)),
                               response(self.cfg.AJAX_URL, comment("2")), response(self.cfg.AJAX_URL, comment("1"))])
        self.crawl(client, checkpoint=cp)
        self.assertEqual(client.calls[1][2]["data"]["cpage"], 2)

    def test_hidden_ajax_button_finishes_after_commit(self):
        cp, store = self.checkpoint(), self.store()
        html = comment() + '<button id="ajaxLoadMoreComments" style="display: none"></button>'
        client = ScriptClient([response(SITE + "movie/", page(number=5)), response(self.cfg.AJAX_URL, html)])
        self.assertEqual(self.crawl(client, store, cp), "completed")
        self.assertEqual(store.count, 1)

    def test_unrecognizable_initial_page_is_not_completed(self):
        cp = self.checkpoint()
        with self.assertRaises(ValueError):
            self.crawl(ScriptClient([response(SITE + "movie/", '<h1>Challenge</h1>')]), checkpoint=cp)
        self.assertFalse(cp.get(SITE + "movie/")["completed"])

    def test_failed_csv_commit_never_advances_cursor(self):
        cp, store = self.checkpoint(), self.store()
        cp.update(SITE + "movie/", post_id="42", next_page=2, status="paused")
        client = ScriptClient([response(SITE + "movie/", page(number=4)), response(self.cfg.AJAX_URL, comment())])
        real_commit = store.commit
        def commit(source, comments):
            if comments:
                raise StorageError("failed durable write")
            return real_commit(source, comments)
        with patch.object(store, "commit", side_effect=commit):
            with self.assertRaises(StorageError):
                self.crawl(client, store, cp)
        self.assertEqual(self.checkpoint().get(SITE + "movie/")["next_page"], 2)

    def test_resume_legacy_cursor_and_reconcile_csv_counts(self):
        self.cfg.STATE_FILE.write_text(json.dumps({"version": 1, "completed_urls": [], "in_progress":
            {"url": SITE + "movie/", "post_id": "42", "next_page": 2}}), encoding="utf-8")
        client = ScriptClient([response(SITE + "movie/", page(number=5)),
                               response(self.cfg.AJAX_URL, comment("2")), response(self.cfg.AJAX_URL, comment("1"))])
        store, cp = self.store(), self.checkpoint()
        self.assertEqual(self.crawl(client, store, cp), "completed")
        self.assertEqual([c[2]["data"]["cpage"] for c in client.calls[1:]], [2, 1])
        self.assertEqual(cp.get(SITE + "movie/")["comments_collected"], 2)

    def test_partial_batch_limit_retains_cursor_and_resumes(self):
        self.cfg.MAX_TOTAL_COMMENTS = 1
        cp, store = self.checkpoint(), self.store()
        client = ScriptClient([response(SITE + "movie/", page(number=3)),
                               response(self.cfg.AJAX_URL, comment("a") + comment("b"))])
        self.assertEqual(self.crawl(client, store, cp), "paused")
        self.assertEqual(cp.get(SITE + "movie/")["next_page"], 2)
        self.cfg.MAX_TOTAL_COMMENTS = None
        client = ScriptClient([response(SITE + "movie/", page(number=3)),
                               response(self.cfg.AJAX_URL, comment("a") + comment("b")), response(self.cfg.AJAX_URL, "")])
        self.assertEqual(self.crawl(client, store, cp), "completed")
        self.assertEqual(store.count, 2)

    def test_storage_commit_precedes_checkpoint_cursor(self):
        store, cp = self.store(), self.checkpoint()
        events = []
        commit, update = store.commit, cp.update
        def commit_spy(*args):
            result = commit(*args)
            events.append("csv")
            return result
        def update_spy(*args, **kwargs):
            if kwargs.get("next_page") == 1:
                self.assertEqual(events[-1], "csv")
            return update(*args, **kwargs)
        client = ScriptClient([response(SITE + "movie/", page(number=3)),
                               response(self.cfg.AJAX_URL, comment()), response(self.cfg.AJAX_URL, "")])
        with patch.object(store, "commit", side_effect=commit_spy), patch.object(cp, "update", side_effect=update_spy):
            self.crawl(client, store, cp)


class StorageCheckpointTests(CrawlerCase):
    def test_thread_safe_global_ids_csv_schema_and_reload(self):
        store = self.store()
        def write(i):
            return store.commit(SITE + f"movie-{i}/", [("shared", "سلام"), (str(i), "متن, با\nخط جدید")])
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(write, range(40)))
        self.assertEqual(store.count, 41)
        self.assertEqual(store.duplicates, 39)
        with self.cfg.OUTPUT_FILE.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            rows = list(reader)
            self.assertEqual(reader.fieldnames, ["source_url", "comment_id", "text"])
            self.assertEqual(len(rows), 41)
            self.assertTrue(any("\n" in row["text"] for row in rows))
        store.close()
        other = self.store()
        self.assertEqual(other.commit(SITE + "different/", [("shared", "edited")]), (0, True))

    def test_old_fallback_hash_compatible(self):
        with self.cfg.OUTPUT_FILE.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=self.cfg.CSV_FIELDS)
            writer.writeheader()
            writer.writerow({"source_url": SITE + "movie/", "comment_id": "text:oldhash", "text": "سلام  دنیا"})
        store = self.store()
        self.assertEqual(store.commit(SITE + "movie/", [(fallback_id(SITE + "movie/", "سلام دنیا"), "سلام دنیا")]), (0, True))
        self.assertEqual(store.commit(SITE + "other/", [("", "سلام دنیا")]), (1, True))

    def test_limits_are_atomic_across_workers(self):
        self.cfg.MAX_TOTAL_COMMENTS = 17
        store = self.store()
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda i: store.commit(SITE + f"m{i}/", [(f"{i}-{j}", "سلام") for j in range(10)]), range(8)))
        self.assertEqual(store.count, 17)
        self.assertTrue(store.at_limit())

    def test_per_movie_limit_includes_existing_rows(self):
        self.cfg.MAX_COMMENTS_PER_MOVIE = 2
        store = self.store()
        self.assertEqual(store.commit(SITE + "movie/", [("1", "سلام"), ("2", "سلام"), ("3", "سلام")]), (2, False))
        self.assertTrue(store.at_limit(SITE + "movie/"))
        self.assertEqual(store.commit(SITE + "other/", [("4", "سلام")]), (1, True))

    def test_more_than_100000_incremental_records(self):
        store = self.store()
        for start in range(0, 100005, 1000):
            store.commit(SITE + "large/", [(str(i), "سلام") for i in range(start, min(start + 1000, 100005))])
        self.assertEqual(store.count, 100005)
        self.assertFalse(hasattr(store, "rows"))
        with self.cfg.OUTPUT_FILE.open(encoding="utf-8-sig", newline="") as file:
            self.assertEqual(sum(1 for _ in csv.DictReader(file)), 100005)

    def test_failed_fsync_prevents_further_writes(self):
        store = self.store()
        with patch("crawler.storage.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(StorageError):
                store.commit(SITE + "movie/", [("1", "سلام")])
        self.assertEqual(store.count, 0)
        with self.assertRaises(StorageError):
            store.commit(SITE + "movie/", [("2", "سلام")])

    def test_incomplete_csv_tail_refused_without_changes(self):
        raw = b'source_url,comment_id,text\r\nhttps://digimoviez.com/movie/,1,partial'
        self.cfg.OUTPUT_FILE.write_bytes(raw)
        with self.assertRaises(StorageError):
            self.store()
        self.assertEqual(self.cfg.OUTPUT_FILE.read_bytes(), raw)

    def test_legacy_csv_requires_opt_in_and_backups_preserve_all_rows(self):
        raw = 'text\nسلام\n""\n'.encode('utf-8-sig')
        self.cfg.OUTPUT_FILE.write_bytes(raw)
        with self.assertRaises(StorageError):
            self.store()
        self.assertEqual(self.cfg.OUTPUT_FILE.read_bytes(), raw)
        self.cfg.ALLOW_LEGACY_CSV_MIGRATION = True
        store = self.store()
        self.assertEqual(store.count, 2)
        self.assertEqual(self.cfg.OUTPUT_FILE.with_suffix('.csv.legacy.bak').read_bytes(), raw)

    def test_legacy_checkpoint_read_only_then_backed_up_on_write(self):
        old = {"version": 1, "completed_urls": [SITE + "done/"], "in_progress":
               {"url": SITE + "movie/", "post_id": "42", "next_page": 9}, "custom": "retain"}
        raw = json.dumps(old).encode()
        self.cfg.STATE_FILE.write_bytes(raw)
        cp = self.checkpoint()
        self.assertTrue(cp.get(SITE + "done/")["completed"])
        self.assertEqual(cp.get(SITE + "movie/")["next_page"], 9)
        self.assertEqual(self.cfg.STATE_FILE.read_bytes(), raw)
        cp.update(SITE + "movie/", next_page=8)
        self.assertEqual(self.cfg.STATE_FILE.with_suffix('.json.v1.bak').read_bytes(), raw)
        self.assertEqual(json.loads(self.cfg.STATE_FILE.read_text())["custom"], "retain")
        self.assertEqual(self.checkpoint().get(SITE + "movie/")["next_page"], 8)

    def test_checkpoint_atomic_failure_preserves_previous_file(self):
        cp = self.checkpoint()
        cp.update(SITE + "movie/", next_page=3)
        raw = self.cfg.STATE_FILE.read_bytes()
        with patch("crawler.checkpoint.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(CheckpointError):
                cp.update(SITE + "movie/", next_page=2)
        self.assertEqual(self.cfg.STATE_FILE.read_bytes(), raw)
        self.assertFalse(self.cfg.STATE_FILE.with_suffix('.json.tmp').exists())

    def test_parallel_checkpoint_updates(self):
        cp = self.checkpoint()
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda i: cp.update(SITE + f"m{i}/", status="completed", next_page=0), range(30)))
        data = json.loads(self.cfg.STATE_FILE.read_text())
        self.assertEqual(len(data["jobs"]), 30)
        self.assertEqual(len(data["completed_urls"]), 30)

    def test_corrupt_checkpoint_never_reset(self):
        self.cfg.STATE_FILE.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.checkpoint()
        self.assertEqual(self.cfg.STATE_FILE.read_text(), '{broken')

    def test_checkpoint_backup_failure_leaves_original_untouched(self):
        raw = b'{"version":1,"completed_urls":[],"in_progress":null}'
        self.cfg.STATE_FILE.write_bytes(raw)
        cp = self.checkpoint()
        with patch('crawler.checkpoint.shutil.copyfileobj', side_effect=OSError('disk error')):
            with self.assertRaises(CheckpointError):
                cp.update(SITE + 'movie/', status='in_progress')
        self.assertEqual(self.cfg.STATE_FILE.read_bytes(), raw)
        self.assertFalse(self.cfg.STATE_FILE.with_suffix('.json.v1.bak').exists())

    def test_process_lock_released_and_reentrant_run_refused(self):
        with RunLock(self.cfg.RUN_LOCK_FILE):
            with self.assertRaises(RuntimeError):
                with RunLock(self.cfg.RUN_LOCK_FILE):
                    pass
        with RunLock(self.cfg.RUN_LOCK_FILE):
            pass


class NetworkRunnerTests(CrawlerCase):
    def test_private_sessions_and_paced_redirect_hops(self):
        pacer = Mock()
        session = Mock(headers={})
        session.request.side_effect = [response(SITE + '?findmovie=tt1', status=302, headers={"Location": "/movie/"}),
                                       response(SITE + "movie/", page())]
        client = HttpClient(pacer, self.cfg, session)
        self.assertEqual(client.request("GET", SITE + '?findmovie=tt1').url, SITE + "movie/")
        self.assertEqual(pacer.wait.call_count, 2)
        self.assertTrue(all(call.kwargs['allow_redirects'] is False for call in session.request.call_args_list))
        session.request.side_effect = [response(SITE + 'movie/', status=302, headers={"Location": "https://evil.test/"})]
        with self.assertRaises(ValueError):
            client.request("GET", SITE + 'movie/')

    def test_retry_after_seconds_dates_timeouts_and_server_errors(self):
        date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
        self.assertGreater(retry_after_seconds(date), 28)
        self.assertEqual(retry_after_seconds('4'), 4)
        self.assertEqual(retry_after_seconds('bad'), 0)
        pacer, session = Mock(), Mock(headers={})
        session.request.side_effect = [requests.Timeout(), response(SITE, status=429, headers={"Retry-After": "3"}), response(SITE)]
        client = HttpClient(pacer, self.cfg, session)
        client.request('GET', SITE)
        self.assertEqual(session.request.call_count, 3)
        self.assertEqual(pacer.defer.call_args_list[-1].args[0], 3)
        session.request.side_effect = [response(SITE, status=503)] * 3
        with self.assertRaises(requests.HTTPError):
            client.request('GET', SITE)

    def test_403_stops_every_worker_without_retry(self):
        pacer = RequestPacer(self.cfg)
        session = Mock(headers={})
        session.request.return_value = response(SITE, status=403)
        with self.assertRaises(PermissionError):
            HttpClient(pacer, self.cfg, session).request('GET', SITE)
        self.assertTrue(pacer.stop.is_set())
        self.assertEqual(session.request.call_count, 1)
        with self.assertRaises(CrawlStopped):
            pacer.wait()

    def test_global_pacing_across_threads(self):
        self.cfg.GLOBAL_MIN_REQUEST_INTERVAL_SECONDS = .015
        pacer = RequestPacer(self.cfg)
        timestamps, lock = [], threading.Lock()
        def acquire(_):
            pacer.wait()
            with lock:
                timestamps.append(time.monotonic())
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(acquire, range(6)))
        self.assertTrue(all(b-a >= .012 for a,b in zip(sorted(timestamps), sorted(timestamps)[1:])))

    def test_parallel_worker_bound_and_session_isolation(self):
        self.cfg.MAX_WORKERS = 3
        barrier = threading.Barrier(3)
        lock, counts, clients = threading.Lock(), {"active": 0, "peak": 0}, []
        def factory():
            result = ScriptClient([])
            clients.append(result)
            return result
        def work(job, client, *args):
            with lock:
                counts['active'] += 1
                counts['peak'] = max(counts['peak'], counts['active'])
            barrier.wait(timeout=3)
            with lock:
                counts['active'] -= 1
            return 'completed'
        jobs = [MovieJob(SITE + f'm{i}/') for i in range(6)]
        with patch('crawler.parallel_runner.crawl_movie', side_effect=work):
            result = run_jobs(jobs, self.store(), self.checkpoint(), self.cfg, client_factory=factory)
        self.assertEqual(counts['peak'], 3)
        self.assertEqual(len(result['completed_urls']), 6)
        self.assertEqual(len({id(c) for c in clients}), 6)
        self.assertTrue(all(c.closed for c in clients))

    def test_failed_movie_does_not_stop_other_jobs(self):
        jobs = [MovieJob(SITE + f'm{i}/') for i in range(4)]
        def work(job, *args):
            if job.canonical_url.endswith('m0/'):
                raise requests.ConnectionError('offline')
            return 'completed'
        with patch('crawler.parallel_runner.crawl_movie', side_effect=work):
            result = run_jobs(jobs, self.store(), self.checkpoint(), self.cfg, client_factory=lambda: ScriptClient([]))
        self.assertEqual(len(result['completed_urls']), 3)
        self.assertEqual(len(result['failed_urls']), 1)
        self.assertFalse(result['stopped'])

    def test_completed_skipped_and_global_limit_prevents_requests(self):
        cp, store = self.checkpoint(), self.store()
        cp.update(SITE + 'done/', status='completed')
        factory = Mock()
        result = run_jobs([MovieJob(SITE + 'done/')], store, cp, self.cfg, client_factory=factory)
        factory.assert_not_called()
        self.assertEqual(result['skipped_urls'], [SITE + 'done/'])
        store.commit(SITE + 'old/', [('old', 'سلام')])
        self.cfg.MAX_TOTAL_COMMENTS = 1
        result = run_jobs([MovieJob(SITE + 'new/')], store, cp, self.cfg, client_factory=factory)
        factory.assert_not_called()
        self.assertEqual(result['paused_urls'], [SITE + 'new/'])

    def test_interrupt_stops_dispatch_and_returns_summary(self):
        jobs = [MovieJob(SITE + f'm{i}/') for i in range(8)]
        with patch('crawler.parallel_runner.wait', side_effect=KeyboardInterrupt), \
             patch('crawler.parallel_runner.crawl_movie', return_value='paused'):
            result = run_jobs(jobs, self.store(), self.checkpoint(), self.cfg, client_factory=lambda: ScriptClient([]))
        self.assertTrue(result['stopped'])

        classified = [url for key in ('completed_urls', 'failed_urls', 'paused_urls', 'skipped_urls') for url in result[key]]
        self.assertEqual(set(classified), {job.canonical_url for job in jobs})
        self.assertEqual(len(classified), len(jobs))

    def test_checkpoint_failure_stops_run(self):
        jobs = [MovieJob(SITE + f'm{i}/') for i in range(8)]
        with patch('crawler.parallel_runner.crawl_movie', side_effect=CheckpointError('disk error')):
            result = run_jobs(jobs, self.store(), self.checkpoint(), self.cfg, client_factory=lambda: ScriptClient([]))
        self.assertTrue(result['stopped'])
        self.assertTrue(result['failed_urls'])

    def test_config_validation_and_path_collisions(self):
        crawler_config.validate(self.cfg)
        self.cfg.MAX_WORKERS = 0
        with self.assertRaises(ValueError):
            crawler_config.validate(self.cfg)
        self.cfg.MAX_WORKERS = 4
        self.cfg.OUTPUT_FILE = self.cfg.STATE_FILE.with_suffix('.json.tmp')
        with self.assertRaises(ValueError):
            crawler_config.validate(self.cfg)

    def test_end_to_end_both_modes_with_fake_http(self):
        self.cfg.CRAWL_MODE = 'both'
        self.cfg.DISCOVERY_SOURCE_URLS = [SITE + 'top/']
        self.cfg.URLS_FILE.write_text(SITE + 'movie/\n', encoding='utf-8')
        clients = []
        class FakeHTTP:
            def __init__(inner, *args):
                clients.append(inner)
            def request(inner, method, url, **kwargs):
                if url == SITE + 'top/':
                    return response(url, listing(['tt1']))
                if '?findmovie=' in url:
                    return response(SITE + 'movie/', page(comment(), 2))
                if method == 'POST':
                    return response(url, comment('older'))
                return response(url, page(comment(), 2))
            def close(inner):
                pass
        with patch('crawler.parallel_runner.HttpClient', FakeHTTP):
            result = run(self.cfg)
        self.assertEqual(result['unique_saved'], 2)
        self.assertEqual(result['scheduled_urls'], 1)
        self.assertEqual(result['discovered_urls'], 1)
        self.assertEqual(result['ajax_pages_requested'], 1)
        self.assertEqual(len(result['completed_urls']), 1)
        self.assertTrue(self.cfg.DISCOVERY_METADATA_FILE.exists())


if __name__ == '__main__':
    unittest.main()
