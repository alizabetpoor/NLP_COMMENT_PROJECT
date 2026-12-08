"""Extract bodies without author/date metadata or nested-reply attribution."""
import hashlib
import re
import unicodedata
from bs4 import BeautifulSoup
import crawler_config as defaults


def normalize_comment_text(element, cfg=defaults):
    for br in element.find_all("br"):
        br.replace_with("\n")
    # strip=True discards the standalone newline strings inserted for <br>.
    text = element.get_text(" ", strip=False).replace("\xa0", " ").replace("\u200b", "")
    text = cfg.HORIZONTAL_WHITESPACE_RE.sub(" ", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" *\n *", "\n", text)).strip()


def fallback_id(source_url, text):
    normalized = " ".join(unicodedata.normalize("NFKC", text).split())
    return "text:" + hashlib.sha256((source_url + "\n" + normalized).encode("utf-8")).hexdigest()


def parse_comments(html, source_url="", cfg=defaults):
    parsed = []
    soup = BeautifulSoup(html, "html.parser")
    containers = soup.select(cfg.COMMENT_CONTAINER_SELECTOR)
    candidates = ([node for root in containers for node in [root, *root.select(cfg.COMMENT_SELECTOR)]]
                  if containers else soup.select(cfg.COMMENT_SELECTOR))
    # Configured top-level scope, nested replies, and bare AJAX fragments all
    # share the same ownership check, without hard-coded ancestor selectors.
    comments = list({id(node): node for node in candidates}.values())
    comment_nodes = {id(node) for node in comments}
    for comment in comments:
        body = next((body for body in comment.select(cfg.COMMENT_TEXT_SELECTOR)
                     if next((parent for parent in body.parents if id(parent) in comment_nodes), None) is comment), None)
        if body is None:
            continue
        text = normalize_comment_text(body, cfg)
        if not text or (cfg.PERSIAN_ONLY and not cfg.PERSIAN_CHAR_RE.search(text)):
            continue
        identity = (comment.get("id") or "").strip() or fallback_id(source_url, text)
        parsed.append((identity, text))
    return parsed
