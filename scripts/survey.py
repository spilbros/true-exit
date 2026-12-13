"""Survey: what active Solana traders' wallets would actually pay out, and what their swaps cost.

Sample (CoinGecko onchain):
  1. tokens of Solana's trending pools (pool liquidity >= $30K)
  2. each token's top traders by USD bought (`tokens/{mint}/top_traders`), unlabeled addresses only,
     fewer than MAX_TRADES_PER_TOKEN buys+sells on that token (more looks like a bot)
  3. wallet balances: $1K-$1M in total, no farming-bot pattern (several tokens in the exact same amount)
Then the site's own code, run locally (nothing is recorded in the site's stats or live checks):
  4. build_report: on-paper value vs what selling every position today would pay, Jupiter-checked
  5. build_receipt: last 30 days of swaps against each pool's price just before

Usage:
    python scripts/survey.py [--tokens 25] [--wallets 80] [--concurrency 3]
Writes data/survey/<timestamp>.json (per-wallet rows) and prints the summary.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.clients.cache import TTLCache  # noqa: E402
from app.clients.coingecko import NETWORK, CoinGeckoClient  # noqa: E402
from app.clients.jupiter import JupiterClient  # noqa: E402
from app.clients.solana_rpc import SolanaRPC  # noqa: E402
from app.config import coingecko_api_key, data_dir, solana_rpc_url  # noqa: E402
from app.core.pools import QUOTE_MINTS  # noqa: E402
from app.services.demo_finder import Candidate, Holding  # noqa: E402
from app.services.portfolio import build_report  # noqa: E402
from app.services.receipt import build_receipt  # noqa: E402

MIN_POOL_LIQ = 30_000
TRADERS_PER_TOKEN = 30
MAX_TRADES_PER_TOKEN = 300
PORTFOLIO_RANGE = (1_000, 1_000_000)
MEANINGFUL_USD = 50
STUCK_LOSS_PCT = 3.0  # a position "can't be sold in full under 3%"
STUCK_MIN_USD = 100


async def trending_tokens(cg: CoinGeckoClient, limit: int) -> list[str]:
    mints: list[str] = []
    for page in range(1, 6):
        for p in await cg.trending_pools(page):
            if float(p["attributes"].get("reserve_in_usd") or 0) < MIN_POOL_LIQ:
                continue
            rel = p["relationships"]
            base = rel["base_token"]["data"]["id"].removeprefix("solana_")
            quote = rel["quote_token"]["data"]["id"].removeprefix("solana_")
            token = base if quote in QUOTE_MINTS else quote if base in QUOTE_MINTS else None
            if token and token not in mints:
                mints.append(token)
        if len(mints) >= limit:
            break
    return mints[:limit]


async def active_traders(cg: CoinGeckoClient, mint: str) -> list[str]:
    try:
        d = await cg._get(
            f"/networks/{NETWORK}/tokens/{mint}/top_traders",
            params={"traders": TRADERS_PER_TOKEN, "sort": "total_buy_usd_desc", "include_address_label": "true"},
        )
    except Exception:
        return []
    out = []
    for t in d["data"]["attributes"]["traders"]:
        if t.get("label") or t.get("name") or t.get("type"):
            continue  # exchanges, LPs, known bots and programs
        if (t.get("total_buy_count") or 0) + (t.get("total_sell_count") or 0) >= MAX_TRADES_PER_TOKEN:
            continue
        out.append(t["address"])
    return out


async def keep_wallet(cg: CoinGeckoClient, wallet: str) -> bool:
    try:
        bal = await cg.wallet_balances(wallet)
    except Exception:
        return False
    total = float(bal.get("total_value_usd") or 0)
    if not PORTFOLIO_RANGE[0] <= total <= PORTFOLIO_RANGE[1]:
        return False
    held = [
        Holding(b["address"], float(b["balance"]), float(b["value_usd"] or 0), float(b.get("total_reserve_in_usd") or 0))
        for b in bal["balances"]
        if float(b.get("value_usd") or 0) >= MEANINGFUL_USD
    ]
    if not any(h.mint not in QUOTE_MINTS for h in held):
        return False
    return not Candidate(wallet, total, held).bot_like


async def sample(cg: CoinGeckoClient, args) -> tuple[list[str], list[str]]:
    if args.wallets_from:
        prev = json.loads(Path(args.wallets_from).read_text())
        print(f"{len(prev['rows'])} wallets from {args.wallets_from}")
        return prev["tokens"], [r["wallet"] for r in prev["rows"]]
    mints = await trending_tokens(cg, args.tokens)
    print(f"{len(mints)} trending tokens")
    traders: list[str] = []
    for ws in await asyncio.gather(*(active_traders(cg, m) for m in mints)):
        traders += [w for w in ws if w not in traders]
    print(f"{len(traders)} unlabeled active traders")
    keep = await asyncio.gather(*(keep_wallet(cg, w) for w in traders))
    wallets = [w for w, k in zip(traders, keep) if k][: args.wallets]
    print(f"{len(wallets)} wallets with $1K-1M and at least one token, no bot pattern")
    return mints, wallets


async def survey_wallet(cg, jup, rpc, wallet: str) -> dict | None:
    try:
        r = await build_report(cg, jup, wallet, rpc=rpc)
    except Exception as e:
        print(f"  {wallet[:6]} report failed: {e}")
        return None
    try:
        rc = await build_receipt(cg, jup, wallet)
    except Exception as e:
        print(f"  {wallet[:6]} receipt failed: {e}")
        rc = None
    counted = [h for h in r.holdings if not h.likely_spam and h.status != "cash"]
    stuck = [h for h in counted if h.status == "analysed" and h.paper_usd >= STUCK_MIN_USD and h.loss_pct > STUCK_LOSS_PCT]
    blocked = [h for h in counted if h.status in ("not_tradable", "no_route")]
    quoted = [h for h in counted if h.jupiter and h.jupiter.vs_range]
    row = {
        "wallet": wallet,
        "paper_usd": r.paper_usd,
        "receive_usd": r.receive_usd,
        "loss_usd": r.loss_usd,
        "loss_pct": r.loss_pct,
        "positions": len(counted),
        "stuck": [{"symbol": h.symbol, "paper_usd": h.paper_usd, "loss_pct": h.loss_pct} for h in stuck],
        "blocked_usd": sum(h.paper_usd for h in blocked),
        "errors": sum(1 for h in r.holdings if h.status == "error"),
        "receipt_unscored": None if rc is None else rc.unscored_swaps,
        "jupiter_quoted": len(quoted),
        "jupiter_inside": sum(1 for h in quoted if h.jupiter.vs_range == "inside"),
        "receipt": None if rc is None else {
            "swaps_found": rc.swaps_found, "counted_swaps": rc.counted_swaps,
            "counted_volume_usd": rc.counted_volume_usd, "overpaid_usd": rc.overpaid_usd, "overpaid_pct": rc.overpaid_pct,
        },
    }
    print(f"  {wallet[:6]}  ${r.paper_usd:>10,.0f} -> ${r.receive_usd:>10,.0f}  -{r.loss_pct:5.1f}%  stuck {len(stuck)}"
          + (f"  receipt {rc.counted_swaps} swaps ${rc.overpaid_usd:,.0f}" if rc else ""))
    return row


def summary(rows: list[dict]) -> dict:
    med = lambda xs: statistics.median(xs) if xs else None  # noqa: E731
    rec = [x["receipt"] for x in rows if x["receipt"] and x["receipt"]["counted_swaps"]]
    paper = sum(x["paper_usd"] for x in rows)
    receive = sum(x["receive_usd"] for x in rows)
    quoted = sum(x["jupiter_quoted"] for x in rows)
    return {
        "wallets": len(rows),
        "holdings_with_errors": sum(x.get("errors", 0) for x in rows),
        "paper_usd": paper,
        "receive_usd": receive,
        "lost_usd": paper - receive,
        "lost_pct_total": (paper - receive) / paper * 100 if paper else None,
        "loss_pct_median": med([x["loss_pct"] for x in rows]),
        "loss_pct_p75": statistics.quantiles([x["loss_pct"] for x in rows], n=4)[2] if len(rows) >= 4 else None,
        "wallets_loss_over_10pct": sum(1 for x in rows if x["loss_pct"] > 10),
        "wallets_with_stuck_position": sum(1 for x in rows if x["stuck"]),
        "wallets_with_blocked": sum(1 for x in rows if x["blocked_usd"] > 0),
        "jupiter_inside_pct": sum(x["jupiter_inside"] for x in rows) / quoted * 100 if quoted else None,
        "jupiter_quoted": quoted,
        "receipt_wallets": len(rec),
        "receipt_volume_usd": sum(x["counted_volume_usd"] for x in rec),
        "receipt_overpaid_usd": sum(x["overpaid_usd"] for x in rec),
        "receipt_overpaid_pct_total": sum(x["overpaid_usd"] for x in rec) / sum(x["counted_volume_usd"] for x in rec) * 100 if rec else None,
        "receipt_overpaid_pct_median": med([x["overpaid_pct"] for x in rec if x["overpaid_pct"] is not None]),
    }


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tokens", type=int, default=25)
    ap.add_argument("--wallets", type=int, default=80)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--wallets-from", help="reuse the wallet sample of an earlier survey JSON")
    args = ap.parse_args()

    cache = TTLCache(data_dir() / "survey-cache.sqlite")
    async with (
        CoinGeckoClient(coingecko_api_key(), cache=cache, concurrency=4) as cg,
        SolanaRPC(solana_rpc_url()) as rpc,
        JupiterClient() as jup,
    ):
        mints, wallets = await sample(cg, args)

        sem = asyncio.Semaphore(args.concurrency)

        async def one(w: str) -> dict | None:
            async with sem:
                return await survey_wallet(cg, jup, rpc, w)

        rows = [r for r in await asyncio.gather(*(one(w) for w in wallets)) if r]
        print(f"CoinGecko calls: {cg.calls} (+{cg.cache_hits} from cache)")

    s = summary(rows)
    out = {"created": datetime.now(timezone.utc).isoformat(), "tokens": mints, "summary": s, "rows": rows}
    d = data_dir() / "survey"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(out, indent=1))
    print(json.dumps(s, indent=1))
    print(f"-> {path}")


if __name__ == "__main__":
    asyncio.run(main())
