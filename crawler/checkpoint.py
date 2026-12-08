"""Atomic per-title checkpoints, preserving and backing up legacy state."""
import copy
import json
import os
import shutil
import threading
from pathlib import Path
import crawler_config as defaults
from crawler.url_resolver import canonicalize


class CheckpointError(RuntimeError):
    """Persistence failure must stop the run, unlike an individual HTTP error."""


def atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def backup_once(path, suffix):
    backup = path.with_suffix(path.suffix + suffix)
    # Never overwrite the original migration backup.
    if not backup.exists():
        temporary = backup.with_suffix(backup.suffix + ".tmp")
        try:
            with path.open("rb") as source, temporary.open("wb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, backup)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    return backup


class CheckpointStore:
    def __init__(self, path, cfg=defaults):
        self.path, self.cfg, self.lock = Path(path), cfg, threading.RLock()
        self.data = {"version": 2, "completed_urls": [], "in_progress": None, "jobs": {}}
        self.needs_backup = False
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.data, dict) or self.data.get("version", 1) not in (1, 2):
                raise ValueError("Unsupported checkpoint; original file left untouched")
            self.needs_backup = self.data.get("version", 1) == 1
            self.data.setdefault("completed_urls", [])
            self.data.setdefault("in_progress", None)
            self.data.setdefault("jobs", {})
            if not isinstance(self.data["completed_urls"], list) or not isinstance(self.data["jobs"], dict):
                raise ValueError("Invalid checkpoint collections")
            for url in self.data["completed_urls"]:
                key = canonicalize(url, cfg)
                self.data["jobs"].setdefault(key, {"canonical_url": key, "status": "completed", "completed": True})
            old = self.data["in_progress"]
            if old:
                if not isinstance(old, dict) or not old.get("url"):
                    raise ValueError("Invalid legacy in_progress checkpoint")
                key = canonicalize(old["url"], cfg)
                self.data["jobs"].setdefault(key, {**old, "canonical_url": key, "status": "in_progress", "completed": False})
            for url, job in self.data["jobs"].items():
                if not isinstance(job, dict):
                    raise ValueError(f"Invalid job checkpoint: {url}")
                page = job.get("next_page")
                if page is not None and (not isinstance(page, int) or page < 0):
                    raise ValueError(f"Invalid pagination checkpoint: {url}")

    def get(self, url):
        with self.lock:
            return copy.deepcopy(self.data["jobs"].get(url, {}))

    def update(self, url, **values):
        with self.lock:
            if self.needs_backup:
                try:
                    backup_once(self.path, ".v1.bak")
                except OSError as exc:
                    raise CheckpointError("Could not back up legacy checkpoint; original left untouched") from exc
                self.needs_backup = False
            job = self.data["jobs"].setdefault(url, {"canonical_url": url})
            job.update(values)
            job["completed"] = job.get("status") == "completed"
            completed = self.data["completed_urls"]
            if job["completed"] and url not in completed:
                completed.append(url)
            # Keep original compatibility fields and unknown metadata intact.
            self.data["version"] = 2
            try:
                atomic_write_json(self.path, self.data)
            except OSError as exc:
                raise CheckpointError("Checkpoint commit failed; stopping collection") from exc
