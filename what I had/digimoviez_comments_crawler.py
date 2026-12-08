"""Collect Persian comments from authorized DigiMoviez pages.

Rows are appended and synced after every response. If interrupted, rerun this
script: data/crawl_state.json resumes the unfinished URL without duplicates.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup, Tag

BASE_DIR = Path(__file__).resolve().parent
URLS_FILE = BASE_DIR / "urls.txt"
OUTPUT_FILE = BASE_DIR / "data" / "movie_comments.csv"
STATE_FILE = BASE_DIR / "data" / "crawl_state.json"
AJAX_URL = "https://digimoviez.com/wp-admin/admin-ajax.php"
COMMENT_SELECTOR = "li.comment"
COMMENT_TEXT_SELECTOR = ".inner_comment_toggle"
LOAD_MORE_SELECTOR = "#ajaxLoadMoreComments"

# Set to None to collect all comments. When set, this includes already saved rows.
TARGET_TOTAL_COMMENTS: int | None = None
# Keep one serial request stream; parallel requests are more likely to trigger a ban.
REQUEST_DELAY_MIN_SECONDS = 1.0
REQUEST_DELAY_MAX_SECONDS = 1.6
REQUEST_TIMEOUT_SECONDS = 30
MAX_RETRIES = 3
PERSIAN_ONLY = True
PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")
WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
USER_AGENT = "PersianNLPResearchCrawler/1.1 (authorized academic collection)"
CSV_FIELDS = ("source_url", "comment_id", "text")


def polite_pause() -> None:
    """Avoid a fixed request cadence while remaining faster than the old 2 s wait."""
    time.sleep(random.uniform(REQUEST_DELAY_MIN_SECONDS, REQUEST_DELAY_MAX_SECONDS))


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {"version": 1, "completed_urls": [], "in_progress": None}
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("state is not an object")
        state.setdefault("version", 1)
        state.setdefault("completed_urls", [])
        state.setdefault("in_progress", None)
        return state
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Cannot safely read checkpoint {STATE_FILE}: {exc}") from exc


class CommentStore:
    """Append-only CSV writer plus a persisted de-duplication index."""

    def __init__(self, path: Path) -> None:
        self.path, self.seen, self.count = path, set(), 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._prepare_existing_file()
        self.file = self.path.open("a", encoding="utf-8-sig", newline="")
        self.writer = csv.DictWriter(self.file, fieldnames=CSV_FIELDS)

    def _prepare_existing_file(self) -> None:
        if not self.path.exists() or self.path.stat().st_size == 0:
            with self.path.open("w", encoding="utf-8-sig", newline="") as file:
                csv.DictWriter(file, fieldnames=CSV_FIELDS).writeheader()
            return
        with self.path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            fields = reader.fieldnames or []
            if fields == list(CSV_FIELDS):
                for row in reader:
                    source, comment_id = row.get("source_url", ""), row.get("comment_id", "")
                    if source and comment_id:
                        self.seen.add((source, comment_id))
                    self.count += 1
                return
            if fields != ["text"]:
                raise RuntimeError(f"Unexpected CSV header in {self.path}: {fields}")
            legacy_texts = [row["text"] for row in reader if row.get("text")]

        # Safely retain a previous one-column dataset by migrating it once.
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for text in legacy_texts:
                comment_id = "legacy:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
                writer.writerow({"source_url": "legacy", "comment_id": comment_id, "text": text})
                self.seen.add(("legacy", comment_id))
                self.count += 1
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, self.path)
        print(f"Migrated {self.count} legacy CSV rows to resumable format.")

    def add(self, source_url: str, comment_id: str, text: str) -> bool:
        key = (source_url, comment_id)
        if key in self.seen:
            return False
        self.writer.writerow({"source_url": source_url, "comment_id": comment_id, "text": text})
        self.file.flush()
        os.fsync(self.file.fileno())
        self.seen.add(key)
        self.count += 1
        return True

    def close(self) -> None:
        self.file.close()


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
    return session


def request_with_retries(session: requests.Session, method: str, url: str, *, referer: str, **kwargs) -> requests.Response:
    headers = dict(kwargs.pop("headers", {}))
    headers["Referer"] = referer
    if method.upper() == "POST":
        headers.update({"X-Requested-With": "XMLHttpRequest", "Origin": "https://digimoviez.com"})
    last_error: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = session.request(method, url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS, **kwargs)
            if response.status_code == 403:
                raise PermissionError(f"The site returned HTTP 403 for {url}. Stop and ask its operator to check access.")
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == MAX_RETRIES:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After", "") if response.status_code == 429 else ""
                try:
                    wait = max(float(retry_after), REQUEST_DELAY_MAX_SECONDS)
                except ValueError:
                    wait = min(60.0, 2**attempt * REQUEST_DELAY_MAX_SECONDS + random.uniform(0, 1))
                print(f"Server returned {response.status_code}; retrying in {wait:.1f}s...")
                time.sleep(wait)
                continue
            response.raise_for_status()
            return response
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
            if attempt == MAX_RETRIES:
                raise
            wait = min(60.0, 2**attempt * REQUEST_DELAY_MAX_SECONDS + random.uniform(0, 1))
            print(f"Request error: {exc}. Retrying in {wait:.1f}s...")
            time.sleep(wait)
    raise last_error or RuntimeError("Request failed after retries.")


def normalize_comment_text(comment_element: Tag) -> str:
    for br in comment_element.find_all("br"):
        br.replace_with("\n")
    text = comment_element.get_text(" ", strip=True).replace("\xa0", " ").replace("\u200b", "")
    text = WHITESPACE_RE.sub(" ", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" *\n *", "\n", text)).strip()


def parse_comments(html: str) -> list[tuple[str, str]]:
    parsed: list[tuple[str, str]] = []
    for comment in BeautifulSoup(html, "html.parser").select(COMMENT_SELECTOR):
        text_element = comment.select_one(COMMENT_TEXT_SELECTOR)
        if text_element is None:
            continue
        text = normalize_comment_text(text_element)
        if not text or (PERSIAN_ONLY and not PERSIAN_CHAR_RE.search(text)):
            continue
        comment_id = (comment.get("id") or "").strip()
        if not comment_id:
            comment_id = "text:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
        parsed.append((comment_id, text))
    return parsed


def read_page_urls() -> list[str]:
    if not URLS_FILE.exists():
        raise FileNotFoundError(f"Could not find {URLS_FILE}. Create urls.txt with one URL per line.")
    urls: list[str] = []
    for raw_line in URLS_FILE.read_text(encoding="utf-8").splitlines():
        url = raw_line.strip()
        if not url or url.startswith("#"):
            continue
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            print(f"Skipping invalid URL: {url}")
            continue
        urls.append(url)
    return urls


def collect_from_url(session: requests.Session, page_url: str, store: CommentStore, state: dict) -> bool:
    """Return True when every available pagination page has been processed."""
    print(f"\nPage: {page_url}")
    previous_progress = state.get("in_progress")
    if not isinstance(previous_progress, dict) or previous_progress.get("url") != page_url:
        previous_progress = None
    # Record the current URL before the first request, without losing a usable
    # pagination checkpoint from an earlier interrupted run.
    state["in_progress"] = previous_progress or {"url": page_url, "post_id": None, "next_page": None}
    atomic_write_json(STATE_FILE, state)
    response = request_with_retries(session, "GET", page_url, referer=page_url)

    def save_comments(html: str) -> tuple[int, bool]:
        added = 0
        for comment_id, text in parse_comments(html):
            if TARGET_TOTAL_COMMENTS is not None and store.count >= TARGET_TOTAL_COMMENTS:
                return added, True
            added += store.add(page_url, comment_id, text)
        return added, False

    added, target_reached = save_comments(response.text)
    print(f"Initial HTML: {added} new comments (dataset total: {store.count})")
    if target_reached:
        return False
    soup = BeautifulSoup(response.text, "html.parser")
    button = soup.select_one(LOAD_MORE_SELECTOR)
    if button is None:
        print("No Load More button found; finished this page.")
        return True
    post_id = (button.get("data-pid") or "").strip()
    try:
        first_next_page = int(button.get("data-page", "")) - 1
    except ValueError:
        first_next_page = 0
    if not post_id or first_next_page < 1:
        print("No valid older-page information found; finished this page.")
        return True

    progress = previous_progress
    if isinstance(progress, dict) and progress.get("url") == page_url and progress.get("post_id") == post_id:
        next_page = int(progress.get("next_page", first_next_page))
    else:
        next_page = first_next_page
    next_page = min(next_page, first_next_page)
    state["in_progress"] = {"url": page_url, "post_id": post_id, "next_page": next_page}
    atomic_write_json(STATE_FILE, state)

    while next_page >= 1:
        print(f"Loading AJAX comment page {next_page}...")
        ajax = request_with_retries(session, "POST", AJAX_URL, referer=page_url, data={"action": "load_more_comments", "post_id": post_id, "cpage": next_page, "sort": "newest"}, headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
        added, target_reached = save_comments(ajax.text)
        print(f"  Added {added}; dataset total: {store.count}")
        if target_reached:
            return False
        next_page -= 1
        state["in_progress"] = {"url": page_url, "post_id": post_id, "next_page": next_page}
        atomic_write_json(STATE_FILE, state)
        if not BeautifulSoup(ajax.text, "html.parser").select(COMMENT_SELECTOR):
            print("No comment elements returned; stopping pagination.")
            break
        if next_page >= 1:
            polite_pause()
    return True


def main() -> None:
    urls = read_page_urls()
    if not urls:
        print("No valid URLs found in urls.txt.")
        return
    state = load_state()
    completed = set(state.get("completed_urls", []))
    session, store = build_session(), CommentStore(OUTPUT_FILE)
    try:
        for index, url in enumerate(urls, 1):
            if url in completed:
                print(f"[{index}/{len(urls)}] Already completed; skipping: {url}")
                continue
            if TARGET_TOTAL_COMMENTS is not None and store.count >= TARGET_TOTAL_COMMENTS:
                break
            print(f"\n[{index}/{len(urls)}]")
            before = store.count
            if not collect_from_url(session, url, store, state):
                print("Target reached; checkpoint retained for a later resume.")
                break
            state["in_progress"] = None
            state["completed_urls"].append(url)
            completed.add(url)
            atomic_write_json(STATE_FILE, state)
            print(f"Finished page: {store.count - before} new comments.")
            if index < len(urls):
                polite_pause()
    finally:
        session.close()
        store.close()
    print(f"\nCrawling finished. Unique saved rows: {store.count}\nCSV: {OUTPUT_FILE}\nCheckpoint: {STATE_FILE}")


if __name__ == "__main__":
    main()
