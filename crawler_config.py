"""All crawler settings. Cleaning's config.py is intentionally independent."""

from pathlib import Path
import re

PROJECT_ROOT = Path(__file__).resolve().parent
CRAWL_MODE = "discovery"  # manual, discovery, both
SITE_URL = "https://digimoviez.com/"
ALLOWED_HOSTS = ("digimoviez.com", "www.digimoviez.com")
DISCOVERY_SOURCE_URLS = [
    SITE_URL + "top-250-movies/",
    SITE_URL + "top-250-tv-series/",
    SITE_URL + "category/%d9%85%db%8c%d9%86%db%8c-%d8%b3%d8%b1%db%8c%d8%a7%d9%84/",
    SITE_URL
    + "category/%d9%be%d8%b1%d8%a8%d8%a7%d8%b2%d8%af%db%8c%d8%af%d8%aa%d8%b1%db%8c%d9%86-%d8%b3%d8%b1%db%8c%d8%a7%d9%84-%d9%87%d8%a7/",
    SITE_URL + "list/25573/",
]
DISCOVERY_MAX_PAGES_PER_SOURCE = None
DISCOVERY_ENTRY_SELECTOR = ".loop_item_list, .item_def_loop"
# Scope direct links to title/cover/read-more areas, excluding cast and genres.
DISCOVERY_LINK_SELECTOR = (
    'a[href*="findmovie="], .cover a[href], .title_h h2 a[href], '
    ".meta_loop_list h2 a[href], .read_more a[href]"
)
DISCOVERY_TITLE_SELECTOR = "h2"
DISCOVERY_IMDB_LINK_SELECTOR = 'a[href*="imdb.com/title/"]'
IMDB_METADATA_HOSTS = ("imdb.com", "www.imdb.com")  # Metadata only; never requested.
DISCOVERY_EXCLUDED_PATH_PREFIXES = (
    "/actor/",
    "/director/",
    "/genre/",
    "/series-genre/",
    "/country/",
    "/category/",
    "/list/",
    "/tag/",
    "/wp-admin/",
    "/wp-content/",
)
DISCOVERY_NEXT_SELECTOR = (
    'a[rel~="next"], .pagination a, .wp-pagenavi a, a.page-numbers'
)
DISCOVERY_PAGINATION_PATH_RE = re.compile(r"/page/\d+/?$")
DISCOVERY_PAGE_QUERY_KEYS = ("page", "paged")
IMDB_ID_RE = re.compile(r"tt\d+")
LOOKUP_QUERY_KEY = "findmovie"
CANONICAL_SELECTOR = 'link[rel~="canonical"]'
OG_URL_SELECTOR = 'meta[property="og:url"]'
MAX_WORKERS = 6
MAX_TOTAL_COMMENTS = None  # Includes existing CSV rows.
MAX_COMMENTS_PER_MOVIE = None  # Includes existing rows for that canonical URL.
MAX_AJAX_PAGES_PER_MOVIE = None  # Per invocation; a limited job remains resumable.
RECRAWL_COMPLETED = False
REQUEST_TIMEOUT_SECONDS = 30
MAX_RETRIES = 3  # Total attempts, including the first.
RETRY_BACKOFF_SECONDS = 2
MAX_RETRY_BACKOFF_SECONDS = 60
RETRY_JITTER_SECONDS = 1
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
GLOBAL_MIN_REQUEST_INTERVAL_SECONDS = 0.5
REQUEST_DELAY_MIN_SECONDS = 0.5
REQUEST_DELAY_MAX_SECONDS = 1.5
MAX_REDIRECTS = 10
REDIRECT_STATUS_CODES = (301, 302, 303, 307, 308)
USER_AGENT = "PersianNLPResearchCrawler/2.0 (authorized academic collection)"
ACCEPT_HEADER = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
COMMENT_CONTAINER_SELECTOR = "#comments > ul > li.comment"
COMMENT_SELECTOR = "li.comment"  # Includes replies and AJAX fragments.
COMMENT_AREA_SELECTOR = "#comments"
COMMENT_TEXT_SELECTOR = ".inner_comment_toggle"
LOAD_MORE_SELECTOR = "#ajaxLoadMoreComments"
PAGINATION_PAGE_ATTRIBUTE = "data-page"
PAGINATION_POST_ATTRIBUTE = "data-pid"
INITIAL_AJAX_PAGE_OFFSET = -1
AJAX_PAGE_STEP = -1
AJAX_URL = SITE_URL + "wp-admin/admin-ajax.php"
AJAX_ACTION = "load_more_comments"
COMMENT_SORT = "newest"
AJAX_CONTENT_TYPE = "application/x-www-form-urlencoded; charset=UTF-8"
EMPTY_AJAX_BODIES = ("", "0")
STOP_ON_NO_NEW_COMMENTS = True
PERSIAN_ONLY = True
PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")
HORIZONTAL_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
URLS_FILE = PROJECT_ROOT / "urls.txt"
OUTPUT_FILE = PROJECT_ROOT / "data" / "movie_comments.csv"
STATE_FILE = PROJECT_ROOT / "data" / "crawl_state.json"
LOGS_DIR = PROJECT_ROOT / "logs"
LOG_FILE = LOGS_DIR / "crawler.log"
DISCOVERY_METADATA_FILE = PROJECT_ROOT / "data" / "discovery_metadata.json"
RUN_LOCK_FILE = PROJECT_ROOT / "data" / "crawler.lock"
CSV_FIELDS = ("source_url", "comment_id", "text")
CSV_ENCODING = "utf-8-sig"
ALLOW_LEGACY_CSV_MIGRATION = False
CONSOLE_LOG_LEVEL = "INFO"
FILE_LOG_LEVEL = "DEBUG"
LOG_FORMAT = "%(asctime)s %(levelname)s [%(threadName)s] %(message)s"
PROGRESS_INTERVAL_SECONDS = 10


def validate(settings=None):
    """Reject unsafe/invalid settings before opening output files."""
    import sys

    c = settings or sys.modules[__name__]
    if c.CRAWL_MODE not in {"manual", "discovery", "both"}:
        raise ValueError("CRAWL_MODE must be manual, discovery, or both")
    if c.MAX_WORKERS < 1 or c.MAX_RETRIES < 1 or c.REQUEST_TIMEOUT_SECONDS <= 0:
        raise ValueError("Workers, attempts, and timeout must be positive")
    for name in (
        "MAX_TOTAL_COMMENTS",
        "MAX_COMMENTS_PER_MOVIE",
        "MAX_AJAX_PAGES_PER_MOVIE",
        "DISCOVERY_MAX_PAGES_PER_SOURCE",
    ):
        value = getattr(c, name)
        if value is not None and (not isinstance(value, int) or value < 1):
            raise ValueError(f"{name} must be a positive integer or None")
    if not 0 <= c.REQUEST_DELAY_MIN_SECONDS <= c.REQUEST_DELAY_MAX_SECONDS:
        raise ValueError("Invalid request delay range")
    if (
        min(
            c.GLOBAL_MIN_REQUEST_INTERVAL_SECONDS,
            c.RETRY_BACKOFF_SECONDS,
            c.MAX_RETRY_BACKOFF_SECONDS,
            c.RETRY_JITTER_SECONDS,
        )
        < 0
    ):
        raise ValueError("Pacing and backoff cannot be negative")
    if c.PROGRESS_INTERVAL_SECONDS <= 0 or c.MAX_REDIRECTS < 0:
        raise ValueError("Invalid progress interval or redirect limit")
    if c.AJAX_PAGE_STEP != -1:
        raise ValueError("Only verified descending comment pagination is supported")
    paths = [
        getattr(c, name).resolve()
        for name in (
            "URLS_FILE",
            "OUTPUT_FILE",
            "STATE_FILE",
            "DISCOVERY_METADATA_FILE",
            "RUN_LOCK_FILE",
            "LOG_FILE",
        )
    ]
    if len(set(paths)) != len(paths):
        raise ValueError(
            "Crawler input, outputs, checkpoint, log, and lock paths must differ"
        )
    derived = [
        p.with_suffix(p.suffix + suffix)
        for p in paths
        for suffix in (".tmp", ".v1.bak", ".legacy.bak")
    ]
    if set(paths).intersection(derived):
        raise ValueError("A configured path collides with a temporary or backup path")
