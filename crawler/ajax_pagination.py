"""One title's sequential AJAX pagination and data-before-checkpoint commits."""
import logging
from bs4 import BeautifulSoup
import crawler_config as defaults
from crawler.comment_extractor import parse_comments
from crawler.http_client import CrawlStopped
from crawler.url_resolver import response_canonical

log = logging.getLogger("digimoviez")


def hidden(button):
    style = (button.get("style") or "").replace(" ", "").lower()
    return button.has_attr("hidden") or button.get("aria-hidden") == "true" or "display:none" in style


def initial_pagination(html, cfg=defaults):
    soup = BeautifulSoup(html, "html.parser")
    button = soup.select_one(cfg.LOAD_MORE_SELECTOR)
    if button is None or hidden(button):
        return None
    post_id = str(button.get(cfg.PAGINATION_POST_ATTRIBUTE) or "").strip()
    try:
        page = int(button.get(cfg.PAGINATION_PAGE_ATTRIBUTE)) + cfg.INITIAL_AJAX_PAGE_OFFSET
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid Load More page metadata; refusing to mark complete") from exc
    if not post_id:
        raise ValueError("Missing Load More post ID")
    return post_id, max(0, page)


def ajax_parameters(post_id, page, cfg=defaults):
    return {"action": cfg.AJAX_ACTION, "post_id": post_id, "cpage": page, "sort": cfg.COMMENT_SORT}


def crawl_movie(job, client, store, checkpoints, stop, metrics, cfg=defaults):
    url = job.canonical_url
    previous = checkpoints.get(url)
    if previous.get("completed") and not cfg.RECRAWL_COMPLETED:
        return "skipped"
    if cfg.RECRAWL_COMPLETED and previous.get("completed"):
        previous = {}
    if stop.is_set() or store.at_limit(url):
        return "paused"
    checkpoints.update(url, status="in_progress", imdb_id=job.imdb_id or previous.get("imdb_id", ""),
                       title=job.title or previous.get("title", ""), error=None)
    log.info("Starting %s", job.title or url)
    response = client.request("GET", url, referer=url)
    try:
        html = response.text
        if response_canonical(response, cfg) != url:
            raise ValueError("Canonical URL changed; resolve this source again before crawling")
    finally:
        response.close()
    soup = BeautifulSoup(html, "html.parser")
    if not (soup.select_one(cfg.COMMENT_AREA_SELECTOR) or soup.select_one(cfg.COMMENT_SELECTOR)
            or soup.select_one(cfg.LOAD_MORE_SELECTOR)):
        raise ValueError("No recognizable comment area; page may have changed or access may be restricted")
    pagination = initial_pagination(html, cfg)
    _, complete = store.commit(url, parse_comments(html, url, cfg))
    if not complete:
        checkpoints.update(url, status="paused", comments_collected=store.source_count(url), stop_reason="comment_limit")
        return "paused"
    if pagination is None:
        checkpoints.update(url, status="completed", next_page=0, comments_collected=store.source_count(url), stop_reason="no_load_more")
        return "completed"
    post_id, first_page = pagination
    page = first_page
    if (str(previous.get("post_id")) == post_id and previous.get("next_page") is not None
            and previous.get("sort", cfg.COMMENT_SORT) == cfg.COMMENT_SORT):
        page = min(previous["next_page"], first_page)
    checkpoints.update(url, post_id=post_id, next_page=page, sort=cfg.COMMENT_SORT,
                       comments_collected=store.source_count(url))
    pages = 0
    while page >= 1:
        if stop.is_set():
            raise CrawlStopped("Stopped between comment pages")
        if store.at_limit(url) or (cfg.MAX_AJAX_PAGES_PER_MOVIE is not None and pages >= cfg.MAX_AJAX_PAGES_PER_MOVIE):
            checkpoints.update(url, status="paused", stop_reason="configured_limit")
            return "paused"
        metrics.ajax_requested()
        response = client.request("POST", cfg.AJAX_URL, referer=url,
                                  data=ajax_parameters(post_id, page, cfg),
                                  headers={"Content-Type": cfg.AJAX_CONTENT_TYPE})
        try:
            html = response.text
        finally:
            response.close()
        parsed = BeautifulSoup(html, "html.parser")
        elements = parsed.select(cfg.COMMENT_SELECTOR)
        if not elements:
            if html.strip() not in cfg.EMPTY_AJAX_BODIES and not parsed.select_one(cfg.COMMENT_AREA_SELECTOR):
                raise ValueError("Unexpected AJAX response; checkpoint retained for retry")
            checkpoints.update(url, status="completed", next_page=0, comments_collected=store.source_count(url), stop_reason="empty_ajax")
            return "completed"
        added, complete = store.commit(url, parse_comments(html, url, cfg))
        if not complete:
            checkpoints.update(url, status="paused", comments_collected=store.source_count(url), stop_reason="comment_limit")
            return "paused"
        pages += 1
        page += cfg.AJAX_PAGE_STEP
        checkpoints.update(url, next_page=page, comments_collected=store.source_count(url))
        button = parsed.select_one(cfg.LOAD_MORE_SELECTOR)
        if button is not None and hidden(button):
            page = 0
            break
        if added == 0 and cfg.STOP_ON_NO_NEW_COMMENTS and page >= 1:
            # A duplicate replay can follow a crash after CSV fsync. Pause this
            # invocation without falsely declaring all older pages complete.
            checkpoints.update(url, status="paused", stop_reason="no_new_comments")
            return "paused"
    checkpoints.update(url, status="completed", next_page=0, comments_collected=store.source_count(url), stop_reason="pagination_exhausted")
    return "completed"
