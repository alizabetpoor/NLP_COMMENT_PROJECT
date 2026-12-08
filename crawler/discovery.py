"""Listing extraction and bounded, same-listing standard pagination."""
import logging
from collections import deque
from urllib.parse import parse_qs, urljoin, urlsplit
from bs4 import BeautifulSoup
import crawler_config as defaults
from crawler.http_client import CrawlStopped, validate_url
from crawler.url_resolver import imdb_id_from_url, resolve_url

log = logging.getLogger("digimoviez")


def extract_entries(html, page_url, cfg=defaults):
    entries = {}
    soup = BeautifulSoup(html, "html.parser")
    for item in soup.select(cfg.DISCOVERY_ENTRY_SELECTOR):
        for anchor in item.select(cfg.DISCOVERY_LINK_SELECTOR):
            url = urljoin(page_url, anchor.get("href", ""))
            try:
                validate_url(url, cfg)
            except ValueError:
                continue
            imdb = imdb_id_from_url(url, cfg)
            if imdb:
                title = anchor.get("title") or anchor.get_text(" ", strip=True)
                entries.setdefault(imdb, {"imdb_id": imdb, "lookup_url": url, "title": title})
    return list(entries.values())


def pagination_links(html, page_url, source, cfg=defaults):
    base = urlsplit(source)
    base_path = cfg.DISCOVERY_PAGINATION_PATH_RE.sub("/", base.path).rstrip("/")
    source_query = parse_qs(base.query)
    links = []
    for a in BeautifulSoup(html, "html.parser").select(cfg.DISCOVERY_NEXT_SELECTOR):
        url = urljoin(page_url, a.get("href", ""))
        try:
            validate_url(url, cfg)
        except ValueError:
            continue
        p = urlsplit(url)
        path = cfg.DISCOVERY_PAGINATION_PATH_RE.sub("/", p.path).rstrip("/")
        query = parse_qs(p.query)
        fixed_query = {k: v for k, v in query.items() if k not in cfg.DISCOVERY_PAGE_QUERY_KEYS}
        fixed_source = {k: v for k, v in source_query.items() if k not in cfg.DISCOVERY_PAGE_QUERY_KEYS}
        if path == base_path and fixed_query == fixed_source and not p.fragment:
            links.append(url)
    return list(dict.fromkeys(links))


def discover(client, cfg=defaults):
    jobs, failures, seen_imdb, seen_urls = [], [], set(), set()
    for source in cfg.DISCOVERY_SOURCE_URLS:
        pending, visited, fingerprints = deque([source]), set(), set()
        while pending and (cfg.DISCOVERY_MAX_PAGES_PER_SOURCE is None or
                           len(visited) < cfg.DISCOVERY_MAX_PAGES_PER_SOURCE):
            page = pending.popleft()
            if page in visited:
                continue
            visited.add(page)
            try:
                response = client.request("GET", page, referer=source)
                try:
                    entries = extract_entries(response.text, response.url, cfg)
                    links = pagination_links(response.text, response.url, source, cfg)
                finally:
                    response.close()
                if not entries:
                    raise ValueError("Listing returned no recognized entries; check selectors/access")
                fingerprint = frozenset(entry["imdb_id"] for entry in entries)
                if fingerprint in fingerprints:
                    log.warning("Repeated listing contents: %s", page)
                    continue
                fingerprints.add(fingerprint)
                pending.extend(link for link in links if link not in visited)
                log.info("Listing %s: %d entries", page, len(entries))
                for entry in entries:
                    if entry["imdb_id"] in seen_imdb:
                        continue
                    seen_imdb.add(entry["imdb_id"])
                    try:
                        job = resolve_url(client, entry["lookup_url"], entry["title"], cfg)
                        if job.canonical_url not in seen_urls:
                            jobs.append(job)
                            seen_urls.add(job.canonical_url)
                    except (CrawlStopped, PermissionError) as exc:
                        failures.append({**entry, "error": str(exc)})
                        log.error("Discovery stopped: %s", exc)
                        return jobs, failures
                    except Exception as exc:
                        failures.append({**entry, "error": str(exc)})
                        log.warning("Lookup failed %s: %s", entry["lookup_url"], exc)
            except (CrawlStopped, PermissionError) as exc:
                failures.append({"listing_url": page, "error": str(exc)})
                log.error("Discovery stopped: %s", exc)
                return jobs, failures
            except Exception as exc:
                failures.append({"listing_url": page, "error": str(exc)})
                log.warning("Listing failed %s: %s", page, exc)
    return jobs, failures
