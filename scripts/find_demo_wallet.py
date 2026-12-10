"""Find public Solana wallets that make a good TrueExit demo.

A good demo wallet looks like our target user: a $1k-50k portfolio of several
small-cap tokens, where part of the on-screen value cannot actually be sold.

Pipeline (all data from CoinGecko):
  1. trending Solana pools -> small-cap tokens (liquidity $30k-2M)
  2. top holders of those tokens -> unlabeled, non-whale wallets
  3. wallet balances -> portfolios of $1k-50k with 3-15 meaningful holdings
  4. drop bot-like wallets (several tokens with the exact same balance)
  5. cheap pre-score (position size vs token liquidity), then the real report
     (the same code the site runs, with Jupiter and Solana RPC) on the best
     candidates: how much is stuck, and whether Jupiter lands in our ranges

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
from app.clients.jupiter import JupiterClient  # noqa: E402
from app.clients.solana_rpc import SolanaRPC  # noqa: E402
from app.config import coingecko_api_key, solana_rpc_url  # noqa: E402
from app.core.pools import QUOTE_MINTS  # noqa: E402
from app.services.portfolio import build_report  # noqa: E402

TOKEN_LIQ_RANGE = (30_000, 2_000_000)
HOLDER_VALUE_RANGE = (200, 50_000)  # value of the trending token in the holder's wallet
PORTFOLIO_RANGE = (1_000, 50_000)
MEANINGFUL_HOLDING_USD = 50
HOLDINGS_RANGE = (3, 15)
SAME_BALANCE_SIG_DIGITS = 4  # balances equal to this many significant digits count as identical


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
    def bot_like(self) -> bool:
        """Several tokens held in exactly the same amount: a farming bot, not a trader."""
        seen = [f"{h.balance:.{SAME_BALANCE_SIG_DIGITS}g}" for h in self.holdings if h.mint not in QUOTE_MINTS]
        return len(seen) != len(set(seen))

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


async def score(cg: CoinGeckoClient, jup: JupiterClient, rpc: SolanaRPC, c: Candidate) -> dict | None:
    """Run the site's report on a candidate and summarise it."""
    try:
        r = await build_report(cg, jup, c.wallet, rpc=rpc)
    except Exception as e:
        print(f"  {c.wallet}: report failed ({type(e).__name__})")
        return None
    quoted = [h for h in r.holdings if h.status == "analysed" and h.jupiter and h.jupiter.quote_usd]
    in_range = [h for h in quoted if h.receive_low_usd <= h.jupiter.quote_usd <= h.receive_high_usd]
    statuses: dict[str, int] = {}
    for h in r.holdings:
        statuses[h.status] = statuses.get(h.status, 0) + 1
    return {"wallet": c.wallet, "report": r, "quoted": len(quoted), "in_range": len(in_range), "statuses": statuses}


def print_scored(s: dict) -> None:
    r = s["report"]
    print(f"\n{s['wallet']}  https://solscan.io/account/{s['wallet']}")
    print(
        f"  on paper ${r.paper_usd:,.0f} -> you'd get ${r.receive_usd:,.0f} "
        f"[{r.receive_low_usd:,.0f}-{r.receive_high_usd:,.0f}]  lose {r.loss_pct:.1f}%  "
        f"Jupiter in range {s['in_range']}/{s['quoted']}  {s['statuses']}"
    )
    for h in sorted(r.holdings, key=lambda h: h.loss_usd, reverse=True)[:6]:
        j = h.jupiter.quote_usd if h.jupiter and h.jupiter.quote_usd else None
        jtxt = f"jup ${j:,.0f}" if j else "jup -"
        print(f"    {h.symbol[:12]:12} {h.status:12} ${h.paper_usd:>9,.0f} -> ${h.receive_usd:>9,.0f}  {jtxt}")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tokens", type=int, default=10, help="small-cap tokens to scan")
    ap.add_argument("--wallets", type=int, default=60, help="holder wallets to fetch balances for")
    ap.add_argument("--deep", type=int, default=6, help="candidates to run the full report on")
    args = ap.parse_args()

    async with CoinGeckoClient(coingecko_api_key()) as cg, JupiterClient() as jup, SolanaRPC(solana_rpc_url()) as rpc:
        mints = await small_cap_tokens(cg, args.tokens)
        print(f"small-cap tokens: {len(mints)}")
        wallets = await holder_wallets(cg, mints, args.wallets)
        print(f"holder wallets:   {len(wallets)}")
        cands = [c for c in await asyncio.gather(*(candidate(cg, w) for w in wallets)) if c]
        bots = [c for c in cands if c.bot_like]
        cands = [c for c in cands if not c.bot_like]
        print(f"matching profile: {len(cands)} (+{len(bots)} bot-like dropped)")
        cands.sort(key=lambda c: c.pre_score, reverse=True)
        scored = [s for s in [await score(cg, jup, rpc, c) for c in cands[: args.deep]] if s]
        scored.sort(key=lambda s: s["report"].loss_usd, reverse=True)
        for s in scored:
            print_scored(s)
        print(f"\nCoinGecko calls: {cg.calls}, Jupiter quotes: {jup.calls}, RPC calls: {rpc.calls}")


if __name__ == "__main__":
    asyncio.run(main())
