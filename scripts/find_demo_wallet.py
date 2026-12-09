"""Find public Solana wallets that make a good TrueExit demo.

A good demo wallet looks like our target user: a $1k-50k portfolio of several
small-cap tokens, where part of the on-screen value cannot actually be sold.

Pipeline (all data from CoinGecko):
  1. trending Solana pools -> small-cap tokens (liquidity $30k-2M)
  2. top holders of those tokens -> unlabeled, non-whale wallets
  3. wallet balances -> portfolios of $1k-50k with 3-15 meaningful holdings
  4. cheap pre-score (position size vs token liquidity), then the full exit
     model on the best candidates: how much of the portfolio is stuck

Usage:
    python scripts/find_demo_wallet.py [--tokens 10] [--wallets 60] [--deep 6]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.clients.coingecko import CoinGeckoClient  # noqa: E402
from app.config import coingecko_api_key  # noqa: E402
from app.core.exit_model import Pool, optimal_split  # noqa: E402
from app.core.pools import CASH_MINTS, QUOTE_MINTS  # noqa: E402
from app.services.liquidity import load_exit_pools  # noqa: E402

TOKEN_LIQ_RANGE = (30_000, 2_000_000)
HOLDER_VALUE_RANGE = (200, 50_000)  # value of the trending token in the holder's wallet
PORTFOLIO_RANGE = (1_000, 50_000)
MEANINGFUL_HOLDING_USD = 50
HOLDINGS_RANGE = (3, 15)


@dataclass
class Holding:
    mint: str
    symbol: str
    balance: float
    price_usd: float
    value_usd: float
    reserve_usd: float
    exit_usd: float | None = None
    no_route: bool = False

    @property
    def loss_pct(self) -> float | None:
        if self.exit_usd is None or self.value_usd <= 0:
            return None
        return (1 - self.exit_usd / self.value_usd) * 100


@dataclass
class Candidate:
    wallet: str
    total_usd: float
    holdings: list[Holding] = field(default_factory=list)

    @property
    def pre_score(self) -> float:
        """USD in positions that are large relative to their token's liquidity."""
        return sum(h.value_usd for h in self.holdings if h.reserve_usd and h.value_usd / h.reserve_usd > 0.01)

    @property
    def paper_usd(self) -> float:
        return sum(h.value_usd for h in self.holdings)

    @property
    def exit_usd(self) -> float:
        return sum(h.exit_usd or 0.0 for h in self.holdings)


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
            symbol=b["symbol"],
            balance=float(b["balance"]),
            price_usd=float(b.get("price_usd") or 0),
            value_usd=float(b["value_usd"] or 0),
            reserve_usd=float(b.get("total_reserve_in_usd") or 0),
        )
        for b in bal["balances"]
        if float(b.get("value_usd") or 0) >= MEANINGFUL_HOLDING_USD
    ]
    if not HOLDINGS_RANGE[0] <= len(holdings) <= HOLDINGS_RANGE[1]:
        return None
    return Candidate(wallet, total, holdings)


async def run_exit_model(cg: CoinGeckoClient, cands: list[Candidate]) -> None:
    prices = {h.mint: h.price_usd for c in cands for h in c.holdings if h.mint not in CASH_MINTS}
    mints = list(prices)
    loaded = await asyncio.gather(
        *(load_exit_pools(cg, m, prices[m] or None) for m in mints), return_exceptions=True
    )
    pools: dict[str, list[Pool]] = {
        m: [b.pool for b in r] if not isinstance(r, BaseException) else [] for m, r in zip(mints, loaded)
    }
    for c in cands:
        for h in c.holdings:
            if h.mint in CASH_MINTS:
                h.exit_usd = h.value_usd  # cash-like; selling SOL/stables is out of scope
                continue
            token_pools = pools.get(h.mint) or []
            if not token_pools:
                h.exit_usd, h.no_route = 0.0, True
                continue
            h.exit_usd = optimal_split(token_pools, h.balance).output_usd


def report(cands: list[Candidate]) -> None:
    cands.sort(key=lambda c: c.paper_usd - c.exit_usd, reverse=True)
    for c in cands:
        stuck = c.paper_usd - c.exit_usd
        share = stuck / c.paper_usd * 100 if c.paper_usd else 0
        print(f"\n{c.wallet}  https://solscan.io/account/{c.wallet}")
        print(
            f"  on paper ${c.paper_usd:,.0f}  ->  you'd get ${c.exit_usd:,.0f}  "
            f"(lose ${stuck:,.0f}, {share:.1f}%)  holdings: {len(c.holdings)}"
        )
        for h in sorted(c.holdings, key=lambda h: h.value_usd - (h.exit_usd or 0), reverse=True)[:6]:
            tag = "  NO ROUTE" if h.no_route else ""
            loss = f"{h.loss_pct:6.1f}%" if h.loss_pct is not None else "   n/a"
            print(f"    {h.symbol[:12]:12} ${h.value_usd:>10,.0f} -> ${h.exit_usd or 0:>10,.0f}  loss {loss}{tag}")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tokens", type=int, default=10, help="small-cap tokens to scan")
    ap.add_argument("--wallets", type=int, default=60, help="holder wallets to fetch balances for")
    ap.add_argument("--deep", type=int, default=6, help="candidates to run the full exit model on")
    args = ap.parse_args()

    async with CoinGeckoClient(coingecko_api_key()) as cg:
        mints = await small_cap_tokens(cg, args.tokens)
        print(f"small-cap tokens: {len(mints)}")
        wallets = await holder_wallets(cg, mints, args.wallets)
        print(f"holder wallets:   {len(wallets)}")
        cands = [c for c in await asyncio.gather(*(candidate(cg, w) for w in wallets)) if c]
        print(f"matching profile: {len(cands)}")
        cands.sort(key=lambda c: c.pre_score, reverse=True)
        deep = cands[: args.deep]
        await run_exit_model(cg, deep)
        report(deep)
        print(f"\nCoinGecko calls: {cg.calls}")
    print("Exit values from the TrueExit model (100% sell of each holding, optimal split across pools).")


if __name__ == "__main__":
    asyncio.run(main())
