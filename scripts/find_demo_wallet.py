"""Find public Solana wallets that make a good TrueExit demo (see app/services/demo_finder.py).

Usage:
    python scripts/find_demo_wallet.py [--tokens 20] [--wallets 150] [--deep 10] [--write]

--write saves the picked examples to $DATA_DIR/examples.json, which /api/examples serves.
Reads COINGECKO_API_KEY from the environment or from .env in the repo root.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.clients.coingecko import CoinGeckoClient  # noqa: E402
from app.clients.jupiter import JupiterClient  # noqa: E402
from app.clients.solana_rpc import SolanaRPC  # noqa: E402
from app.config import coingecko_api_key, data_dir, solana_rpc_url  # noqa: E402
from app.services import demo_finder  # noqa: E402


def print_scored(s: demo_finder.Scored) -> None:
    r = s.report
    statuses: dict[str, int] = {}
    for h in r.holdings:
        statuses[h.status] = statuses.get(h.status, 0) + 1
    print(f"\n{s.wallet}  https://solscan.io/account/{s.wallet}  {'usable' if s.usable else 'rejected'}")
    print(
        f"  on paper ${r.paper_usd:,.0f} -> you'd get ${r.receive_usd:,.0f} "
        f"[{r.receive_low_usd:,.0f}-{r.receive_high_usd:,.0f}]  lose {r.loss_pct:.1f}%  "
        f"Jupiter in range {s.in_range}/{s.quoted}  {statuses}"
    )
    for h in sorted(r.holdings, key=lambda h: h.loss_usd, reverse=True)[:6]:
        j = h.jupiter.quote_usd if h.jupiter and h.jupiter.quote_usd else None
        print(f"    {h.symbol[:12]:12} {h.status:12} ${h.paper_usd:>9,.0f} -> ${h.receive_usd:>9,.0f}  "
              + (f"jup ${j:,.0f}" if j else "jup -"))


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tokens", type=int, default=20, help="small-cap tokens to scan")
    ap.add_argument("--wallets", type=int, default=150, help="holder wallets to fetch balances for")
    ap.add_argument("--deep", type=int, default=10, help="candidates to run the full report on")
    ap.add_argument("--write", action="store_true", help="save picked examples for /api/examples")
    args = ap.parse_args()

    async with CoinGeckoClient(coingecko_api_key()) as cg, JupiterClient() as jup, SolanaRPC(solana_rpc_url()) as rpc:
        scored = await demo_finder.find_candidates(cg, jup, rpc, tokens=args.tokens, wallets=args.wallets, deep=args.deep)
        for s in sorted(scored, key=lambda s: s.report.loss_usd, reverse=True):
            print_scored(s)
        examples = demo_finder.pick_examples(scored)
        print("\npicked:")
        for e in examples:
            print(f"  {e.scenario or '-':8} {e.wallet}  ${e.paper_usd:,.0f} -> ${e.receive_usd:,.0f}")
        if args.write:
            path = data_dir() / "examples.json"
            demo_finder.write_examples(path, examples)
            print(f"saved {path}")
        print(f"\nCoinGecko calls: {cg.calls}, Jupiter quotes: {jup.calls}, RPC calls: {rpc.calls}")


if __name__ == "__main__":
    asyncio.run(main())
