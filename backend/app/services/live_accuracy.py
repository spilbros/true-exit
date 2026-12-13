"""Live accuracy: every comparison of our pool model with a Jupiter quote that a user's
request already made, kept in SQLite and summed up for the homepage and /methodology.

What is scored is the raw pool model, before the product swaps in Jupiter's figure when
it is lower (JupiterCheck.model_usd / diff_pct / vs_range), the same thing the published
accuracy run scores. One row per token, kind and size band per hour: a popular token
checked every minute counts once an hour, so it can't swamp the numbers.
"""

from __future__ import annotations

import math
import sqlite3
import statistics
import time
from dataclasses import dataclass
from pathlib import Path

from app.schemas import PortfolioReport, SellQuote, TradeCheckReport, Verification

_SCHEMA = """
CREATE TABLE IF NOT EXISTS live_checks (
    ts REAL NOT NULL,
    hour INTEGER NOT NULL,
    mint TEXT NOT NULL,
    kind TEXT NOT NULL,
    size_band INTEGER NOT NULL,
    size_usd REAL NOT NULL,
    model_usd REAL NOT NULL,
    jupiter_usd REAL NOT NULL,
    error_pct REAL NOT NULL,
    in_range INTEGER NOT NULL,
    confidence TEXT,
    UNIQUE (mint, kind, size_band, hour)
)
"""
MIN_CHECKS = 10  # below this, the summary says "collecting" instead of a percentage
WINDOWS = {"24h": 24 * 3600, "7d": 7 * 24 * 3600, "all": None}


@dataclass(frozen=True)
class Comparison:
    mint: str
    kind: str  # "sell": selling a position or an amount; "round_trip": buy, then sell back
    size_usd: float
    model_usd: float
    jupiter_usd: float
    error_pct: float  # model / Jupiter - 1, in percent
    in_range: bool  # Jupiter's quote inside our model's range
    confidence: str | None


def size_band(usd: float) -> int:
    """Half-decade bands: $100-316, $316-1K, $1K-3.2K, …"""
    return math.floor(math.log10(max(usd, 1.0)) * 2)


def comparisons(report: object) -> list[Comparison]:
    """The model-vs-Jupiter checks inside a report; empty when there are none."""
    out: list[Comparison] = []

    def add(mint, kind, size, model, jup, err, vs, conf):
        if jup and model and err is not None and vs is not None and size > 0:
            out.append(Comparison(mint, kind, size, model, jup, err, vs == "inside", conf))

    if isinstance(report, PortfolioReport):
        for h in report.holdings:
            j = h.jupiter
            if h.status == "analysed" and j and not h.likely_spam:
                add(h.mint, "sell", h.paper_usd, j.model_usd, j.quote_usd, j.diff_pct, j.vs_range,
                    h.exit.confidence if h.exit else None)
    elif isinstance(report, TradeCheckReport):
        c, j = report.check, report.jupiter
        if c and j:
            add(report.token.mint, "round_trip", c.usd, j.model_sell_usd, j.sell_usd, j.diff_pct, j.vs_range, c.confidence)
    elif isinstance(report, SellQuote):
        j = report.jupiter
        add(report.mint, "sell", report.paper_usd, j.model_usd, j.quote_usd, j.diff_pct, j.vs_range, report.confidence)
    elif isinstance(report, Verification):
        for r in report.rows:
            if r.in_range is not None:
                add(report.mint, "sell", r.size_usd, r.model_usd, r.jupiter_usd, r.error_pct,
                    "inside" if r.in_range else "outside", r.confidence)
    return out


def summarize(errors: list[float], inside: list[bool]) -> dict:
    """In-range share and |error| median / p90 (nearest rank), all in percent."""
    n = len(errors)
    if n < MIN_CHECKS:
        return {"checks": n, "in_range_pct": None, "median_abs_err_pct": None, "p90_abs_err_pct": None}
    abs_err = sorted(abs(e) for e in errors)
    return {
        "checks": n,
        "in_range_pct": round(100 * sum(inside) / n, 1),
        "median_abs_err_pct": round(statistics.median(abs_err), 2),
        "p90_abs_err_pct": round(abs_err[math.ceil(0.9 * n) - 1], 2),
    }


class LiveAccuracy:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(_SCHEMA)

    def record(self, report: object, now: float | None = None) -> int:
        """Store the report's comparisons; returns how many were new."""
        now = time.time() if now is None else now
        before = self._db.total_changes
        for c in comparisons(report):
            self._db.execute(
                "INSERT OR IGNORE INTO live_checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now, int(now // 3600), c.mint, c.kind, size_band(c.size_usd), c.size_usd, c.model_usd,
                 c.jupiter_usd, c.error_pct, int(c.in_range), c.confidence),
            )
        return self._db.total_changes - before

    def summary(self, window: str = "24h", now: float | None = None) -> dict:
        now = time.time() if now is None else now
        span = WINDOWS[window]
        since_ts = now - span if span else 0.0
        rows = self._db.execute(
            "SELECT kind, error_pct, in_range, mint FROM live_checks WHERE ts >= ?", (since_ts,)
        ).fetchall()
        first = self._db.execute("SELECT MIN(ts) FROM live_checks").fetchone()[0]
        out = {
            "window": window,
            "started_at": first,  # first check ever logged; None before any
            **summarize([r[1] for r in rows], [bool(r[2]) for r in rows]),
            "tokens": len({r[3] for r in rows}),
            "min_checks": MIN_CHECKS,
            "by_kind": {},
        }
        for kind in ("sell", "round_trip"):
            sub = [r for r in rows if r[0] == kind]
            out["by_kind"][kind] = summarize([r[1] for r in sub], [bool(r[2]) for r in sub])
        return out

    def close(self) -> None:
        self._db.close()
