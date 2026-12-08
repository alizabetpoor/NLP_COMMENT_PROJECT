"""Private sessions, globally paced requests, retries, and checked redirects."""
import logging
import random
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import requests
import crawler_config as defaults

log = logging.getLogger("digimoviez")


class CrawlStopped(Exception):
    """Cooperative shutdown; the current page must remain resumable."""


def validate_url(url, cfg=defaults):
    p = urlsplit(url)
    if (p.scheme not in {"http", "https"} or p.hostname not in cfg.ALLOWED_HOSTS
            or p.username or p.password or p.port not in (None, 80, 443)):
        raise ValueError(f"Destination is outside the configured site: {url}")
    return url


class RequestPacer:
    """One scheduler for all threads, including redirects and retry cooldowns."""
    def __init__(self, cfg=defaults, stop=None):
        self.cfg = cfg
        self.stop = stop or threading.Event()
        self.lock = threading.Lock()
        self.next_request = 0.0

    def defer(self, seconds):
        with self.lock:
            self.next_request = max(self.next_request, time.monotonic() + seconds)

    def wait(self):
        while not self.stop.is_set():
            with self.lock:
                now = time.monotonic()
                delay = self.next_request - now
                if delay <= 0:
                    interval = max(self.cfg.GLOBAL_MIN_REQUEST_INTERVAL_SECONDS,
                                   random.uniform(self.cfg.REQUEST_DELAY_MIN_SECONDS,
                                                  self.cfg.REQUEST_DELAY_MAX_SECONDS))
                    self.next_request = now + interval
                    return
            if self.stop.wait(delay):
                break
        raise CrawlStopped("Crawler stopping")


def retry_after_seconds(value):
    try:
        return max(0.0, float(value))
    except (ValueError, TypeError):
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0.0


class HttpClient:
    def __init__(self, pacer, cfg=defaults, session=None):
        self.cfg, self.pacer = cfg, pacer
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": cfg.USER_AGENT, "Accept": cfg.ACCEPT_HEADER})

    def close(self):
        self.session.close()

    def request(self, method, url, *, referer=None, **kwargs):
        """Follow normal Location redirects manually so every hop is paced/validated.

        This is Requests redirect handling with an explicit bounded loop rather
        than allow_redirects=True, which would bypass the global scheduler.
        """
        headers = dict(kwargs.pop("headers", {}))
        if referer:
            headers["Referer"] = referer
        if method.upper() == "POST":
            headers.update({"X-Requested-With": "XMLHttpRequest", "Origin": self.cfg.SITE_URL.rstrip("/")})
        for hop in range(self.cfg.MAX_REDIRECTS + 1):
            validate_url(url, self.cfg)
            response = self._send(method, url, headers, kwargs)
            if response.status_code not in self.cfg.REDIRECT_STATUS_CODES:
                validate_url(response.url, self.cfg)
                return response
            location = response.headers.get("Location")
            response.close()
            if not location or hop == self.cfg.MAX_REDIRECTS:
                raise requests.TooManyRedirects(f"Invalid or excessive redirects: {url}")
            url = urljoin(url, location)
            if response.status_code == 303 or (response.status_code in (301, 302) and method.upper() == "POST"):
                method = "GET"
                kwargs.pop("data", None)
                kwargs.pop("json", None)
                headers.pop("Content-Type", None)
        raise requests.TooManyRedirects(url)

    def _send(self, method, url, headers, kwargs):
        for attempt in range(self.cfg.MAX_RETRIES):
            self.pacer.wait()
            try:
                response = self.session.request(method, url, headers=headers,
                                                timeout=self.cfg.REQUEST_TIMEOUT_SECONDS,
                                                allow_redirects=False, **kwargs)
            except (requests.Timeout, requests.ConnectionError):
                if attempt + 1 == self.cfg.MAX_RETRIES:
                    raise
                wait = self._backoff(attempt)
                log.warning("Network error for %s; retry in %.1fs", url, wait)
                self.pacer.defer(wait)
                continue
            if response.status_code == 403:
                response.close()
                self.pacer.stop.set()
                raise PermissionError(f"HTTP 403 for {url}; collection stopped. Check authorized access with the operator.")
            if response.status_code in self.cfg.RETRY_STATUS_CODES:
                wait = max(self._backoff(attempt), retry_after_seconds(response.headers.get("Retry-After")))
                self.pacer.defer(wait)
                if attempt + 1 < self.cfg.MAX_RETRIES:
                    log.warning("HTTP %s for %s; retry in %.1fs", response.status_code, url, wait)
                    response.close()
                    continue
            try:
                response.raise_for_status()
            except requests.RequestException:
                response.close()
                raise
            return response
        raise RuntimeError("No request attempts configured")

    def _backoff(self, attempt):
        return min(self.cfg.MAX_RETRY_BACKOFF_SECONDS,
                   self.cfg.RETRY_BACKOFF_SECONDS * 2 ** attempt + random.uniform(0, self.cfg.RETRY_JITTER_SECONDS))
