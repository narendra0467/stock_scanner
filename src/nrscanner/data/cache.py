"""Tiny on-disk TTL cache for provider datasets.

Yahoo throttles aggressive clients and a full scan is ~100 requests, so every dataset is cached with a
TTL suited to how fast it changes (prices: minutes, statements: a day). Entries are pickles written
atomically; a corrupt or unreadable entry is treated as a miss.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

_MISS = object()
CACHE_FORMAT = 1          # bump to invalidate every existing entry after a breaking change


def default_cache_dir() -> Path:
    override = os.environ.get("NRSCANNER_CACHE_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cache" / "nrscanner"


class DiskCache:
    def __init__(self, directory: Optional[Path | str] = None, enabled: bool = True):
        self.directory = Path(directory) if directory else default_cache_dir()
        self.enabled = enabled
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        if enabled:
            self.directory.mkdir(parents=True, exist_ok=True)

    # -- paths ---------------------------------------------------------------------------------
    def _path(self, key: str) -> Path:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        readable = re.sub(r"[^A-Za-z0-9._-]+", "_", key)[:80]
        return self.directory / f"{readable}.{digest}.pkl"

    def _lock_for(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    # -- primitives ----------------------------------------------------------------------------
    def get(self, key: str, ttl: float) -> Any:
        """Cached value, or the module-level ``_MISS`` sentinel when absent / expired / unreadable."""
        if not self.enabled:
            return _MISS
        path = self._path(key)
        try:
            with path.open("rb") as handle:
                stored_at, version, value = pickle.load(handle)
        except Exception:  # noqa: BLE001 - missing, truncated or incompatible entry == miss
            return _MISS
        if version != CACHE_FORMAT or (time.time() - stored_at) > ttl:
            return _MISS
        return value

    def set(self, key: str, value: Any) -> None:
        if not self.enabled:
            return
        path = self._path(key)
        try:
            fd, tmp = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
            with os.fdopen(fd, "wb") as handle:
                pickle.dump((time.time(), CACHE_FORMAT, value), handle, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001 - a cache that cannot write must never break a scan
            try:
                os.unlink(tmp)  # type: ignore[possibly-undefined]
            except Exception:  # noqa: BLE001
                pass

    def cached(self, key: str, ttl: float, loader: Callable[[], Any], refresh: bool = False) -> Any:
        """Return the cached value for ``key`` or call ``loader`` and store its result.

        Exceptions from ``loader`` propagate and nothing is stored, so failures are retried next time.
        Concurrent callers of the same key wait for one load instead of stampeding Yahoo.
        """
        if not refresh:
            hit = self.get(key, ttl)
            if hit is not _MISS:
                return hit
        with self._lock_for(key):
            if not refresh:
                hit = self.get(key, ttl)
                if hit is not _MISS:
                    return hit
            value = loader()
            self.set(key, value)
            return value

    def clear(self) -> int:
        """Delete every entry; returns how many files were removed."""
        removed = 0
        if self.directory.exists():
            for path in self.directory.glob("*.pkl"):
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
