"""Listing extraction and bounded, same-listing standard pagination."""
import logging
from collections import deque
from urllib.parse import parse_qs, parse_qsl, unquote, urljoin, urlsplit
from bs4 import BeautifulSoup
import crawler_config as defaults
from crawler.http_client import CrawlStopped, validate_url
from crawler.url_resolver import MovieJob, canonicalize, imdb_id_from_url, is_content_url, resolve_url

log = logging.getLogger("digimoviez")


def extract_entries(html, page_url, cfg=defaults):
    entries, seen_imdb, seen_urls = [], set(), set()
    soup = BeautifulSoup(html, "html.parser")
    for item in soup.select(cfg.DISCOVERY_ENTRY_SELECTOR):
        # An external IMDb anchor supplies identity, never a request destination.
        item_imdb = ""
        for anchor in item.select(cfg.DISCOVERY_IMDB_LINK_SELECTOR):
            parsed = urlsplit(urljoin(page_url, anchor.get("href", "")))
            parts = parsed.path.strip("/").split("/")
            if (parsed.hostname in cfg.IMDB_METADATA_HOSTS and len(parts) >= 2
                    and parts[0] == "title" and cfg.IMDB_ID_RE.fullmatch(parts[1])):
                item_imdb = parts[1]
                break
        heading = item.select_one(cfg.DISCOVERY_TITLE_SELECTOR)
        for anchor in item.select(cfg.DISCOVERY_LINK_SELECTOR):
            url = urljoin(page_url, anchor.get("href", ""))
            try:
                validate_url(url, cfg)
            except ValueError:
                continue
            imdb = imdb_id_from_url(url, cfg)
            if imdb:
                identity = ("imdb", imdb)
            else:
                if (not is_content_url(url, cfg) or
                        unquote(urlsplit(url).path).startswith(cfg.DISCOVERY_EXCLUDED_PATH_PREFIXES)):
                    continue
                url = canonicalize(url, cfg)
                identity = ("url", url)
                imdb = item_imdb
            duplicate = identity in seen_urls or (imdb and imdb in seen_imdb)
            seen_urls.add(identity)
            if imdb:
                seen_imdb.add(imdb)
            if not duplicate:
                title = anchor.get("title") or (heading.get_text(" ", strip=True) if heading else "") or anchor.get_text(" ", strip=True)
                # lookup_url remains the submitted entry URL for compatibility;
                # it may now be a direct content URL as well as a lookup URL.
                entries.append({"imdb_id": imdb, "lookup_url": url, "title": title})
    return entries


def listing_page_key(url):
    """Equivalent percent-escape spellings and query orders share one visit."""
    parsed = urlsplit(url)
    return (unquote(parsed.path).rstrip("/"), tuple(sorted(parse_qsl(parsed.query, keep_blank_values=True))))


def pagination_links(html, page_url, source, cfg=defaults):
    base = urlsplit(source)
    base_path = cfg.DISCOVERY_PAGINATION_PATH_RE.sub("/", unquote(base.path)).rstrip("/")
    source_query = parse_qs(base.query, keep_blank_values=True)
    links = []
    for a in BeautifulSoup(html, "html.parser").select(cfg.DISCOVERY_NEXT_SELECTOR):
        url = urljoin(page_url, a.get("href", ""))
        try:
            validate_url(url, cfg)
        except ValueError:
            continue
        p = urlsplit(url)
        path = cfg.DISCOVERY_PAGINATION_PATH_RE.sub("/", unquote(p.path)).rstrip("/")
        query = parse_qs(p.query, keep_blank_values=True)
        fixed_query = {k: v for k, v in query.items() if k not in cfg.DISCOVERY_PAGE_QUERY_KEYS}
        fixed_source = {k: v for k, v in source_query.items() if k not in cfg.DISCOVERY_PAGE_QUERY_KEYS}
        if path == base_path and fixed_query == fixed_source and not p.fragment:
            links.append(url)
    return list(dict.fromkeys(links))


def discover(client, cfg=defaults):
    jobs, failures, seen_imdb, seen_urls = [], [], set(), set()
    for source in cfg.DISCOVERY_SOURCE_URLS:
        pending, visited, fingerprints = deque([source]), set(), set()
        queued = {listing_page_key(source)}
        while pending and (cfg.DISCOVERY_MAX_PAGES_PER_SOURCE is None or
                           len(visited) < cfg.DISCOVERY_MAX_PAGES_PER_SOURCE):
            page = pending.popleft()
            key = listing_page_key(page)
            if key in visited:
                continue
            visited.add(key)
            try:
                response = client.request("GET", page, referer=source)
                try:
                    entries = extract_entries(response.text, response.url, cfg)
                    links = pagination_links(response.text, response.url, source, cfg)
                finally:
                    response.close()
                if not entries:
                    raise ValueError("Listing returned no recognized entries; check selectors/access")
                fingerprint = frozenset(("imdb", entry["imdb_id"]) if entry["imdb_id"] else
                                        ("url", entry["lookup_url"]) for entry in entries)
                if fingerprint in fingerprints:
                    log.warning("Repeated listing contents: %s", page)
                    continue
                fingerprints.add(fingerprint)
                for link in links:
                    key = listing_page_key(link)
                    if key not in queued:
                        queued.add(key)
                        pending.append(link)
                log.info("Listing %s: %d entries", page, len(entries))
                for entry in entries:
                    imdb = entry["imdb_id"]
                    url = entry["lookup_url"]
                    if (imdb and imdb in seen_imdb) or (not imdb_id_from_url(url, cfg) and url in seen_urls):
                        continue
                    if imdb:
                        seen_imdb.add(imdb)
                    try:
                        job = resolve_url(client, entry["lookup_url"], entry["title"], cfg)
                        if imdb and not job.imdb_id:
                            job = MovieJob(job.canonical_url, job.title, imdb, job.lookup_url)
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
