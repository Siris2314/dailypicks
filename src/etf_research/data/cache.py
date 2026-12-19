"""Tiny pickle-based disk cache so repeated runs don't re-download market data."""
from __future__ import annotations

import hashlib
import logging
import pickle
import time
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")
log = logging.getLogger(__name__)


class DiskCache:
    def __init__(self, directory: Path, ttl_hours: float, enabled: bool = True):
        self.directory = Path(directory)
        self.ttl = ttl_hours * 3600
        self.enabled = enabled

    def _file(self, key: str) -> Path:
        digest = hashlib.sha1(key.encode()).hexdigest()[:16]
        safe = "".join(c if c.isalnum() else "_" for c in key)[:40]
        return self.directory / f"{safe}-{digest}.pkl"

    def get_or_set(self, key: str, compute: Callable[[], T]) -> T:
        f = self._file(key)
        if self.enabled and f.exists() and time.time() - f.stat().st_mtime < self.ttl:
            try:
                with f.open("rb") as fh:
                    return pickle.load(fh)
            except Exception:  # corrupt or incompatible cache entry: recompute
                log.debug("ignoring unreadable cache file %s", f)
        value = compute()
        if self.enabled:
            self.directory.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            with tmp.open("wb") as fh:
                pickle.dump(value, fh)
            tmp.replace(f)
        return value
