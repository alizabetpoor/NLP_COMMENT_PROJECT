"""Site-only canonical URLs and IMDb lookup resolution."""
from dataclasses import dataclass, asdict
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit
from bs4 import BeautifulSoup
import crawler_config as defaults
from crawler.http_client import validate_url


@dataclass(frozen=True)
class MovieJob:
    canonical_url: str
    title: str = ""
    imdb_id: str = ""
    lookup_url: str = ""

    def metadata(self):
        return asdict(self)


def canonicalize(url, cfg=defaults):
    validate_url(url, cfg)
    p = urlsplit(url)
    path = p.path or "/"
    if path != "/":
        path = path.rstrip("/") + "/"
    # All permitted host aliases use one identity and scheme.
    site = urlsplit(cfg.SITE_URL)
    return urlunsplit((site.scheme, site.netloc, path, "", ""))


def imdb_id_from_url(url, cfg=defaults):
    value = parse_qs(urlsplit(url).query).get(cfg.LOOKUP_QUERY_KEY, [""])[0]
    return value if cfg.IMDB_ID_RE.fullmatch(value) else ""


def is_content_url(url, cfg=defaults):
    p = urlsplit(url)
    return p.path not in ("", "/") and not p.query and not any(
        canonicalize(url, cfg) == canonicalize(source, cfg) for source in cfg.DISCOVERY_SOURCE_URLS)


def response_canonical(response, cfg=defaults):
    validate_url(response.url, cfg)
    soup = BeautifulSoup(response.text, "html.parser")
    for selector, attr in ((cfg.CANONICAL_SELECTOR, "href"), (cfg.OG_URL_SELECTOR, "content")):
        tag = soup.select_one(selector)
        if tag and tag.get(attr):
            candidate = urljoin(response.url, tag[attr])
            validate_url(candidate, cfg)
            if is_content_url(candidate, cfg):
                return canonicalize(candidate, cfg)
    if not is_content_url(response.url, cfg):
        raise ValueError(f"Lookup did not resolve to a content page: {response.url}")
    return canonicalize(response.url, cfg)


def resolve_url(client, url, title="", cfg=defaults):
    validate_url(url, cfg)
    response = client.request("GET", url, referer=cfg.SITE_URL)
    try:
        canonical = response_canonical(response, cfg)
        soup = BeautifulSoup(response.text, "html.parser")
        if not (soup.select_one(cfg.COMMENT_AREA_SELECTOR) or
                soup.select_one(cfg.COMMENT_SELECTOR) or soup.select_one(cfg.LOAD_MORE_SELECTOR)):
            raise ValueError(f"Resolved page has no recognizable comment area: {canonical}")
        return MovieJob(canonical, title, imdb_id_from_url(url, cfg), url)
    finally:
        response.close()
