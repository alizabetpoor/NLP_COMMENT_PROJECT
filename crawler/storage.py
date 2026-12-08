"""One synchronized append-only writer and compact deduplication index."""
import csv
import os
import threading
from collections import Counter
from pathlib import Path
import crawler_config as defaults
from crawler.checkpoint import backup_once
from crawler.comment_extractor import fallback_id
from crawler.url_resolver import canonicalize


class StorageError(RuntimeError):
    """Do not continue after a possibly partial durable write."""


class RunLock:
    """OS-released advisory lock; safe to restart after process/computer failure."""
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        self.file.seek(0, os.SEEK_END)
        if not self.file.tell():
            self.file.write(b"\0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise RuntimeError("Another crawler holds the output lock") from exc
        return self

    def __exit__(self, *args):
        if self.file:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            self.file.close()


class CommentStore:
    def __init__(self, path, cfg=defaults):
        self.path, self.cfg = Path(path), cfg
        self.lock = threading.RLock()
        self.seen, self.sources = set(), Counter()
        self.count = self.saved = self.duplicates = self.received = 0
        self.broken = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._load()
        self.file = self.path.open("a", encoding=cfg.CSV_ENCODING, newline="")
        self.writer = csv.DictWriter(self.file, fieldnames=cfg.CSV_FIELDS)
        if self.path.stat().st_size == 0:
            self.writer.writeheader()
            self.file.flush()
            os.fsync(self.file.fileno())

    def _key(self, source, identity, text):
        if not identity or identity.startswith(("text:", "legacy:")):
            return (source, fallback_id(source, text))
        return identity

    def _load(self):
        if not self.path.exists() or not self.path.stat().st_size:
            return
        with self.path.open("rb") as raw:
            raw.seek(-1, os.SEEK_END)
            if raw.read(1) not in (b"\n", b"\r"):
                raise StorageError("CSV has an incomplete tail. Back up and inspect it before resuming; nothing was changed.")
        with self.path.open(encoding=self.cfg.CSV_ENCODING, newline="") as file:
            reader = csv.DictReader(file, strict=True)
            if reader.fieldnames == ["text"]:
                if not self.cfg.ALLOW_LEGACY_CSV_MIGRATION:
                    raise StorageError("Legacy one-column CSV: enable ALLOW_LEGACY_CSV_MIGRATION for a backed-up migration")
                legacy = True
            elif reader.fieldnames != list(self.cfg.CSV_FIELDS):
                raise StorageError(f"Unexpected CSV schema: {reader.fieldnames}")
            else:
                legacy = False
            if not legacy:
                for row in reader:
                    if None in row or any(v is None for v in row.values()):
                        raise StorageError("Malformed CSV row; original left untouched")
                    source = canonicalize(row["source_url"], self.cfg) if row["source_url"] != "legacy" else "legacy"
                    self.seen.add(self._key(source, row["comment_id"], row["text"]))
                    self.sources[source] += 1
                    self.count += 1
        if legacy:
            self._migrate_legacy()
            self._load()

    def _migrate_legacy(self):
        backup_once(self.path, ".legacy.bak")
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with self.path.open(encoding=self.cfg.CSV_ENCODING, newline="") as source, temporary.open(
                    "w", encoding=self.cfg.CSV_ENCODING, newline="") as target:
                writer = csv.DictWriter(target, fieldnames=self.cfg.CSV_FIELDS)
                writer.writeheader()
                for row in csv.DictReader(source, strict=True):
                    if None in row or row.get("text") is None:
                        raise StorageError("Malformed legacy CSV; migration aborted")
                    text = row["text"]
                    writer.writerow({"source_url": "legacy", "comment_id": fallback_id("legacy", text), "text": text})
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def source_count(self, url):
        with self.lock:
            return self.sources[url]

    def at_limit(self, url=None):
        with self.lock:
            return ((self.cfg.MAX_TOTAL_COMMENTS is not None and self.count >= self.cfg.MAX_TOTAL_COMMENTS)
                    or (url is not None and self.cfg.MAX_COMMENTS_PER_MOVIE is not None
                        and self.sources[url] >= self.cfg.MAX_COMMENTS_PER_MOVIE))

    def commit(self, source, comments):
        """Return (durably saved, entire batch processed); limits retain page cursor."""
        with self.lock:
            if self.broken:
                raise StorageError("Storage stopped after an earlier write failure")
            self.received += len(comments)
            pending, keys = [], set()
            complete = True
            for identity, text in comments:
                identity = identity or fallback_id(source, text)
                key = self._key(source, identity, text)
                if key in self.seen or key in keys:
                    self.duplicates += 1
                    continue
                if ((self.cfg.MAX_TOTAL_COMMENTS is not None and self.count + len(pending) >= self.cfg.MAX_TOTAL_COMMENTS)
                        or (self.cfg.MAX_COMMENTS_PER_MOVIE is not None and
                            self.sources[source] + len(pending) >= self.cfg.MAX_COMMENTS_PER_MOVIE)):
                    complete = False
                    break
                pending.append({"source_url": source, "comment_id": identity, "text": text})
                keys.add(key)
            if pending:
                try:
                    self.writer.writerows(pending)
                    self.file.flush()
                    os.fsync(self.file.fileno())
                except BaseException as exc:
                    self.broken = True
                    raise StorageError("CSV commit failed; checkpoint must not advance") from exc
                self.seen.update(keys)
                self.count += len(pending)
                self.saved += len(pending)
                self.sources[source] += len(pending)
            return len(pending), complete

    def snapshot(self):
        with self.lock:
            return {"total_rows": self.count, "unique_saved": self.saved,
                    "comments_received": self.received, "duplicates_skipped": self.duplicates}

    def close(self):
        self.file.close()
