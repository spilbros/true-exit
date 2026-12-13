"""Small SQLite TTL cache for upstream API responses.

Values are JSON documents keyed by request (path + sorted query params). Expired
rows are ignored on read and pruned opportunistically on write. The cache is
shared by every request the API serves; access happens on the event-loop thread,
and each operation is a single short statement, so a plain sqlite3 connection is
enough.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires_at REAL NOT NULL
)
"""
_PRUNE_EVERY = 500  # writes


class TTLCache:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(_SCHEMA)
        self._writes = 0

    def get(self, key: str, now: float | None = None) -> Any | None:
        entry = self.get_entry(key, now)
        return entry[0] if entry else None

    def get_entry(self, key: str, now: float | None = None) -> tuple[Any, float] | None:
        """(value, expires_at): with the TTL it was stored under, tells when it was fetched."""
        row = self._db.execute(
            "SELECT value, expires_at FROM http_cache WHERE key = ? AND expires_at > ?",
            (key, time.time() if now is None else now),
        ).fetchone()
        return (json.loads(row[0]), row[1]) if row else None

    def set(self, key: str, value: Any, ttl: float, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._db.execute(
            "INSERT OR REPLACE INTO http_cache (key, value, expires_at) VALUES (?, ?, ?)",
            (key, json.dumps(value, separators=(",", ":")), now + ttl),
        )
        self._writes += 1
        if self._writes % _PRUNE_EVERY == 0:
            self._db.execute("DELETE FROM http_cache WHERE expires_at <= ?", (now,))

    def close(self) -> None:
        self._db.close()


def cache_key(path: str, params: dict[str, Any] | None) -> str:
    if not params:
        return path
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
