"""Find public Solana wallets that make good TrueExit examples.

A good example looks like our target user: a $1k-50k portfolio of several
small-cap tokens, where part of the on-screen value cannot actually be sold.

Pipeline (CoinGecko, then the site's own report):
  1. trending Solana pools -> small-cap tokens (liquidity $30k-2M)
  2. top holders of those tokens -> unlabeled, non-whale wallets
  3. wallet balances -> portfolios of $1k-50k with 3-15 meaningful holdings
  4. drop bot-like wallets (several tokens held in exactly the same amount)
  5. cheap pre-score (position size vs token liquidity), then build_report (the
     same code the site runs, with Jupiter and Solana RPC) on the best candidates
  6. keep wallets where Jupiter mostly lands in our ranges, and pick one per
     scenario (stuck / blocked / liquid)

A full run costs about 1,100 CoinGecko calls and takes 2-3 minutes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.core.pools import QUOTE_MINTS
from app.schemas import PortfolioReport
from app.services.portfolio import build_report

log = logging.getLogger(__name__)

TOKEN_LIQ_RANGE = (30_000, 2_000_000)
HOLDER_VALUE_RANGE = (200, 50_000)  # value of the trending token in the holder's wallet
PORTFOLIO_RANGE = (1_000, 50_000)
MEANINGFUL_HOLDING_USD = 50
HOLDINGS_RANGE = (3, 15)
SAME_BALANCE_SIG_DIGITS = 4  # balances equal to this many significant digits count as identical

MIN_IN_RANGE_SHARE = 0.5  # of positions with a Jupiter quote, share inside our range
STUCK_MIN_LOSS_PCT = 15.0
BLOCKED_MIN_USD = 100.0
LIQUID_MAX_LOSS_PCT = 12.0
MAX_EXAMPLES = 12

SCENARIO_TITLES = {
    "stuck": "Worth a lot on paper, thin pools behind it",
    "blocked": "Holds tokens Jupiter won't trade",
    "liquid": "A mostly liquid portfolio",
}


@dataclass
class Holding:
    mint: str
    balance: float
    value_usd: float
    reserve_usd: float


@dataclass
class Candidate:
    wallet: str
    total_usd: float
    holdings: list[Holding] = field(default_factory=list)

    @property
    def bot_like(self) -> bool:
        """Several tokens held in exactly the same amount: a farming bot, not a trader."""
        seen = [f"{h.balance:.{SAME_BALANCE_SIG_DIGITS}g}" for h in self.holdings if h.mint not in QUOTE_MINTS]
        return len(seen) != len(set(seen))

    @property
    def pre_score(self) -> float:
        """USD in positions that are large relative to their token's liquidity."""
        return sum(h.value_usd for h in self.holdings if h.reserve_usd and h.value_usd / h.reserve_usd > 0.01)


@dataclass
class Scored:
    wallet: str
    report: PortfolioReport
    quoted: int  # analysed positions with a Jupiter quote
    in_range: int  # ... of which Jupiter falls inside our range

    @property
    def blocked_usd(self) -> float:
        return sum(h.paper_usd for h in self.report.holdings
                   if h.status in ("not_tradable", "jupiter_only", "no_route") and not h.likely_spam)

    @property
    def usable(self) -> bool:
        r = self.report
        return (
            r.paper_usd >= PORTFOLIO_RANGE[0]
            and self.quoted > 0
            and self.in_range / self.quoted >= MIN_IN_RANGE_SHARE
            and not any(h.status == "error" for h in r.holdings)
        )


@dataclass(frozen=True)
class Example:
    wallet: str
    scenario: str | None  # stuck / blocked / liquid, or None for the random pool only
    title: str | None
    paper_usd: float | None
    receive_usd: float | None
    loss_pct: float | None


async def small_cap_tokens(cg: CoinGeckoClient, limit: int) -> list[str]:
    mints: list[str] = []
    for page in (1, 2, 3):
        for p in await cg.trending_pools(page):
            reserve = float(p["attributes"].get("reserve_in_usd") or 0)
            if not TOKEN_LIQ_RANGE[0] <= reserve <= TOKEN_LIQ_RANGE[1]:
                continue
            rel = p["relationships"]
            base = rel["base_token"]["data"]["id"].removeprefix("solana_")
            quote = rel["quote_token"]["data"]["id"].removeprefix("solana_")
            token = base if quote in QUOTE_MINTS else quote if base in QUOTE_MINTS else None
            if token and token not in QUOTE_MINTS and token not in mints:
                mints.append(token)
        if len(mints) >= limit:
            break
    return mints[:limit]


async def holder_wallets(cg: CoinGeckoClient, mints: list[str], limit: int) -> list[str]:
    results = await asyncio.gather(*(cg.top_holders(m) for m in mints), return_exceptions=True)
    wallets: list[str] = []
    for holders in results:
        if isinstance(holders, BaseException):
            continue
        for h in holders:
            value = float(h.get("value") or 0)
            if h.get("label") is None and HOLDER_VALUE_RANGE[0] <= value <= HOLDER_VALUE_RANGE[1]:
                if h["address"] not in wallets:
                    wallets.append(h["address"])
    return wallets[:limit]


async def candidate(cg: CoinGeckoClient, wallet: str) -> Candidate | None:
    try:
        bal = await cg.wallet_balances(wallet)
    except Exception:
        return None
    total = float(bal.get("total_value_usd") or 0)
    if not PORTFOLIO_RANGE[0] <= total <= PORTFOLIO_RANGE[1]:
        return None
    holdings = [
        Holding(
            mint=b["address"],
            balance=float(b["balance"]),
            value_usd=float(b["value_usd"] or 0),
            reserve_usd=float(b.get("total_reserve_in_usd") or 0),
        )
        for b in bal["balances"]
        if float(b.get("value_usd") or 0) >= MEANINGFUL_HOLDING_USD
    ]
    if not HOLDINGS_RANGE[0] <= len(holdings) <= HOLDINGS_RANGE[1]:
        return None
    return Candidate(wallet, total, holdings)


async def score(cg: CoinGeckoClient, jup: JupiterClient, rpc: SolanaRPC | None, wallet: str) -> Scored | None:
    """Run the site's report on a wallet and count how often Jupiter lands in our range."""
    try:
        r = await build_report(cg, jup, wallet, rpc=rpc)
    except Exception as e:
        log.info("report for %s failed: %r", wallet, e)
        return None
    quoted = [h for h in r.holdings if h.status == "analysed" and h.jupiter and h.jupiter.quote_usd]
    in_range = [h for h in quoted if h.receive_low_usd <= h.jupiter.quote_usd <= h.receive_high_usd]
    return Scored(wallet, r, len(quoted), len(in_range))


async def find_candidates(
    cg: CoinGeckoClient, jup: JupiterClient, rpc: SolanaRPC | None,
    *, tokens: int = 20, wallets: int = 150, deep: int = 10,
) -> list[Scored]:
    mints = await small_cap_tokens(cg, tokens)
    holders = await holder_wallets(cg, mints, wallets)
    cands = [c for c in await asyncio.gather(*(candidate(cg, w) for w in holders)) if c and not c.bot_like]
    cands.sort(key=lambda c: c.pre_score, reverse=True)
    scored = [s for s in [await score(cg, jup, rpc, c.wallet) for c in cands[:deep]] if s]
    log.info("demo finder: %d tokens, %d holders, %d candidates, %d scored", len(mints), len(holders), len(cands), len(scored))
    return scored


def pick_examples(scored: list[Scored]) -> list[Example]:
    """One wallet per scenario (if any qualifies), then the rest of the usable ones."""
    usable = [s for s in scored if s.usable]
    chosen: dict[str, Scored] = {}
    stuck = [s for s in usable if s.report.loss_pct >= STUCK_MIN_LOSS_PCT]
    if stuck:
        chosen["stuck"] = max(stuck, key=lambda s: s.report.loss_usd)
    blocked = [s for s in usable if s.blocked_usd >= BLOCKED_MIN_USD and s not in chosen.values()]
    if blocked:
        chosen["blocked"] = max(blocked, key=lambda s: s.blocked_usd)
    liquid = [s for s in usable if s.report.loss_pct < LIQUID_MAX_LOSS_PCT and s not in chosen.values()]
    if liquid:
        chosen["liquid"] = max(liquid, key=lambda s: (s.in_range / s.quoted, s.quoted))

    def example(s: Scored, scenario: str | None) -> Example:
        r = s.report
        return Example(s.wallet, scenario, SCENARIO_TITLES.get(scenario or ""), round(r.paper_usd, 2),
                       round(r.receive_usd, 2), round(r.loss_pct, 2))

    out = [example(s, k) for k, s in chosen.items()]
    rest = sorted((s for s in usable if s not in chosen.values()), key=lambda s: s.report.loss_usd, reverse=True)
    out += [example(s, None) for s in rest]
    return out[:MAX_EXAMPLES]


def write_examples(path: Path, examples: list[Example], now: datetime | None = None) -> None:
    """Atomic write, so the API never reads a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = {
        "generated_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "examples": [asdict(e) for e in examples],
    }
    tmp.write_text(json.dumps(payload, indent=1))
    tmp.replace(path)
