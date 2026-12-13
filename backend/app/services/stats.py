"""Usage counter for the homepage: how many distinct wallets were checked and how much of
their paper value would not come back out. Wallets are stored as SHA-256
hashes (no addresses kept), one row per wallet holding its latest report, so re-checks don't inflate totals."""

from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wallet_checks (
    wallet_hash TEXT PRIMARY KEY,
    paper_usd REAL NOT NULL,
    receive_usd REAL NOT NULL,
    first_at REAL NOT NULL,
    last_at REAL NOT NULL,
    checks INTEGER NOT NULL
)
"""


CUSTODY_PAPER_USD = 100_000_000


class Stats:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(_SCHEMA)

    def record(self, wallet: str, paper_usd: float, receive_usd: float, now: float | None = None) -> None:
        if paper_usd <= 0:
            return
        now = time.time() if now is None else now
        h = hashlib.sha256(wallet.encode()).hexdigest()
        self._db.execute(
            """INSERT INTO wallet_checks VALUES (?, ?, ?, ?, ?, 1)
               ON CONFLICT(wallet_hash) DO UPDATE SET paper_usd = excluded.paper_usd,
                 receive_usd = excluded.receive_usd, last_at = excluded.last_at, checks = checks + 1""",
            (h, paper_usd, receive_usd, now, now),
        )

    def summary(self) -> dict:
        """Totals over traders' wallets: exchange and custody wallets (over CUSTODY_PAPER_USD
        on paper) leave through the exchange, and one of them would swamp every total."""
        n, paper, receive, since, checks, gap = self._db.execute(
            "SELECT COUNT(*), COALESCE(SUM(paper_usd), 0), COALESCE(SUM(receive_usd), 0), MIN(first_at), "
            "COALESCE(SUM(checks), 0), COALESCE(MAX(paper_usd - receive_usd), 0) "
            "FROM wallet_checks WHERE paper_usd <= ?", (CUSTODY_PAPER_USD,)
        ).fetchone()
        return {
            "wallets": n, "checks": checks, "paper_usd": round(paper, 2),
            "lost_usd": round(max(paper - receive, 0), 2), "since": since,
            "largest_gap_usd": round(max(gap, 0), 2),
        }

    def close(self) -> None:
        self._db.close()
