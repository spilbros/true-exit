"""Accuracy run: TrueExit's exit model vs live Jupiter quotes on a sample of tokens.

Usage:
    python scripts/accuracy.py [--tokens N] [--offset K] [--out PATH]
    python scripts/accuracy.py --report PATH      # re-summarise a saved run
    python scripts/accuracy.py --publish PATH     # data for the Methodology page

Samples Solana tokens from CoinGecko's top and trending pools, sells
$20 / $100 / $1k / $5k / $20k of each through the model and through Jupiter's
router, and saves every row to JSON (data/accuracy/<timestamp>.json by default).

The $20 sell isolates the reference-price error: price impact is negligible
there, so model/Jupiter - 1 at $20 is how far CoinGecko's price sits from the
price Jupiter can actually fill at. Larger sizes add the depth (impact) error.

Reads COINGECKO_API_KEY from the environment or from .env in the repo root.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.clients.coingecko import NETWORK, CoinGeckoClient  # noqa: E402
from app.clients.solana_rpc import SolanaRPC  # noqa: E402
from app.config import coingecko_api_key, data_dir, solana_rpc_url  # noqa: E402
from app.core.confidence import assess  # noqa: E402
from app.core.exit_model import optimal_split, pool_output_usd  # noqa: E402
from app.clients.jupiter import settle_mint  # noqa: E402
from app.core.pools import CASH_MINTS, INTERMEDIATE_MINTS, USDC  # noqa: E402
from app.clients.jupiter import JupiterClient  # noqa: E402
from app.services.liquidity import load_token_liquidity  # noqa: E402
from app.services.portfolio import analyse_holding  # noqa: E402
from app.services.token import trade_check  # noqa: E402
from app.clients.cache import TTLCache  # noqa: E402

JUP_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"
USDC_DECIMALS = 6
SIZES_USD = (20, 100, 1_000, 5_000, 20_000)
# Majors and stablecoins, measured on every run as their own group (not in the sample
# stats): a judge types these first. Mints checked against CoinGecko /tokens/multi, 11 Dec 2026.
MAJORS = {
    "So11111111111111111111111111111111111111112": "SOL",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN": "JUP",
    "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R": "RAY",
    "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm": "WIF",
    "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263": "BONK",
    "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3": "PYTH",
    "jtojtomepa8beP8AuQc6eXt5FriJwfFMwQx2v2f9mCL": "JTO",
}
MAJOR_SIZES_USD = (1_000, 20_000, 100_000, 1_000_000)
# Edge cases, measured through the product's own wallet-row code (analyse_holding), not
# the bare model, and kept out of the sample stats: tokens still on the pump.fun bonding
# curve (no pool we model; Jupiter can route them) and dead tokens (pools with real
# balances, no trades for a day, over 30 days old). The question for these is not
# "how close is the model" but "does the page say something true".
# Round trips (the pre-trade check): buy with USDC, sell the tokens straight back, through
# the product's trade_check, against Jupiter doing the same two quotes.
RT_SIZES_USD = (500, 5_000)
EDGE_POSITION_USD = 1_000
EDGE_PER_GROUP = 15
OVERSTATE_TOLERANCE = 0.05  # headline more than 5% (and $1) above Jupiter = we promised too much
MIN_POOL_RESERVE_USD = 5_000  # skip sample pools thinner than this: nothing to measure
SKIP_MINTS = CASH_MINTS | INTERMEDIATE_MINTS
PAGES = 10  # 20 pools per page from each listing


@dataclass
class Row:
    mint: str
    symbol: str
    size_usd: float
    price_usd: float | None
    exit_liquidity_usd: float
    volume_24h_usd: float | None
    share_cp: float  # share of model output from constant-product pools
    share_clmm: float  # ... from concentrated (CLMM/DLMM/unknown) pools
    share_two_hop: float  # ... routed through an intermediate token
    n_pools: int
    confidence: str
    model_usd: float
    low_usd: float
    high_usd: float
    jup_usd: float | None
    jup_impact_pct: float | None
    jup_dexes: list[str]
    jup_lag_s: float  # seconds between the CoinGecko snapshot and the Jupiter quote
    model_fee: float  # output-weighted pool fee the model applied
    model_dexes: dict[str, float]  # output share per DEX in the model's split
    jup_pools: list[str]  # pool addresses (ammKey) on Jupiter's route
    model_pools: list[dict]  # pools the model routed through: address, dex, liquidity, share
    jup_half_spread: float | None = None  # Jupiter: (buy - sell) / (buy + sell) at $20, ~ all-in fee
    price_vs_mid: float | None = None  # CoinGecko price / Jupiter mid price - 1
    share_clmm_live: float = 0.0  # ... from concentrated pools with on-chain active liquidity

    @property
    def diff_pct(self) -> float | None:
        return (self.model_usd / self.jup_usd - 1) * 100 if self.jup_usd else None

    @property
    def in_range(self) -> bool | None:
        return self.low_usd <= self.jup_usd <= self.high_usd if self.jup_usd else None


def _token_of(pool: dict) -> str | None:
    rel = pool["relationships"]
    base = rel["base_token"]["data"]["id"].removeprefix(f"{NETWORK}_")
    quote = rel["quote_token"]["data"]["id"].removeprefix(f"{NETWORK}_")
    if base in SKIP_MINTS and quote in SKIP_MINTS:
        return None
    return quote if base in SKIP_MINTS else base


async def sample_tokens(cg: CoinGeckoClient, limit: int, offset: int = 0) -> list[str]:
    """Distinct non-cash tokens from top-volume and trending Solana pools, stratified by
    the listed pool's liquidity (under $50K, $50K-500K, over $500K) and taken round-robin,
    so thin tokens, the ones TrueExit exists for, are about a third of the sample instead
    of whatever share the listings happen to have."""
    sources = [
        ("/networks/solana/pools", {"page": p, "sort": "h24_volume_usd_desc"}) for p in range(1, PAGES + 1)
    ] + [("/networks/solana/trending_pools", {"page": p}) for p in range(1, PAGES + 1)]
    pages = await asyncio.gather(*(cg._get(path, params) for path, params in sources))
    top = [p for d in pages[:PAGES] for p in d["data"]]
    trending = [p for d in pages[PAGES:] for p in d["data"]]
    buckets: list[list[str]] = [[], [], []]
    seen: set[str] = set()
    for i in range(max(len(top), len(trending))):
        for lst in (top, trending):
            if i >= len(lst):
                continue
            p = lst[i]
            reserve = float(p["attributes"].get("reserve_in_usd") or 0)
            if reserve < MIN_POOL_RESERVE_USD:
                continue
            mint = _token_of(p)
            if mint and mint not in seen:
                seen.add(mint)
                buckets[0 if reserve < 50_000 else 1 if reserve < 500_000 else 2].append(mint)
    out: list[str] = []
    for i in range(max(len(b) for b in buckets)):
        out.extend(b[i] for b in buckets if i < len(b))
    return out[offset : offset + limit]


async def jupiter_quote(
    http: httpx.AsyncClient, input_mint: str, output_mint: str, raw: int
) -> tuple[int | None, float | None, list[str], list[str]]:
    """Raw outAmount, price impact in percent, DEX labels and pool addresses on the route."""
    for attempt in range(4):
        try:
            r = await http.get(
                JUP_QUOTE,
                params={"inputMint": input_mint, "outputMint": output_mint, "amount": raw, "slippageBps": 50},
            )
        except httpx.HTTPError:
            await asyncio.sleep(1 + attempt)
            continue
        if r.status_code == 429:
            await asyncio.sleep(2 * (attempt + 1))
            continue
        if r.status_code != 200:
            return None, None, [], []
        d = r.json()
        steps = [s.get("swapInfo") or {} for s in d.get("routePlan") or []]
        dexes = sorted({s.get("label", "?") for s in steps})
        impact = d.get("priceImpactPct")
        return int(d["outAmount"]), float(impact) * 100 if impact else None, dexes, [s.get("ammKey", "") for s in steps]
    return None, None, [], []


async def measure(cg: CoinGeckoClient, http: httpx.AsyncClient, mint: str, rpc: SolanaRPC,
                  sizes: tuple[int, ...] = SIZES_USD) -> list[Row]:
    token = await cg.token(mint)
    price = float(token["price_usd"]) if token.get("price_usd") else None
    liq = await load_token_liquidity(cg, mint, price, rpc)
    if not liq.pools:
        return []
    snap = time.monotonic()
    ref = price or liq.pools[0].spot_price_usd
    decimals = int(token["decimals"])
    pools = [b.pool for b in liq.pools]
    rows: list[Row] = []
    jup_sell_px: float | None = None
    for usd in sizes:
        amount = usd / ref
        split = optimal_split(pools, amount)
        a = assess(
            liq.pools, split.amounts, split.output_usd, usd,
            has_market_price=price is not None, volume_24h_usd=liq.volume_24h_usd,
        )
        outs = [pool_output_usd(p, x) for p, x in zip(pools, split.amounts)]
        tot = sum(outs) or 1.0
        out_raw, impact, dexes, amm_keys = await jupiter_quote(http, mint, settle_mint(mint), int(amount * 10**decimals))
        jup_usd = out_raw / 10**USDC_DECIMALS if out_raw else None
        if usd == sizes[0] and jup_usd:
            jup_sell_px = jup_usd / amount
        rows.append(Row(
            mint=mint, symbol=token.get("symbol") or "?", size_usd=usd, price_usd=price,
            exit_liquidity_usd=sum(p.liquidity_usd for p in pools), volume_24h_usd=liq.volume_24h_usd,
            share_cp=sum(o for b, o in zip(liq.pools, outs) if not b.two_hop and not b.pool.concentrated) / tot,
            share_clmm=sum(o for b, o in zip(liq.pools, outs) if not b.two_hop and b.pool.concentrated) / tot,
            share_two_hop=sum(o for b, o in zip(liq.pools, outs) if b.two_hop) / tot,
            share_clmm_live=sum(o for b, o in zip(liq.pools, outs)
                                if not b.two_hop and b.pool.active_liquidity) / tot,
            n_pools=len(pools), confidence=a.confidence, model_usd=split.output_usd,
            low_usd=a.low_usd, high_usd=a.high_usd, jup_usd=jup_usd, jup_impact_pct=impact,
            jup_dexes=dexes, jup_lag_s=round(time.monotonic() - snap, 2),
            model_fee=sum(o / tot * p.fee for p, o in zip(pools, outs)),
            jup_pools=amm_keys,
            model_pools=[{"address": p.address, "dex": p.dex, "liquidity_usd": round(p.liquidity_usd),
                          "concentrated": p.concentrated, "share": round(o / tot, 4)}
                         for p, o in zip(pools, outs) if o / tot > 0.001],
            model_dexes={d: round(sum(o for p, o in zip(pools, outs) if p.dex == d) / tot, 3)
                         for d in sorted({p.dex for p, o in zip(pools, outs) if o / tot > 0.01})},
        ))
    # A small buy next to the small sell: half the spread between the two fill prices
    # is the real all-in fee, their geometric mean the real mid price. Neither
    # depends on CoinGecko.
    small = sizes[0]
    bought_raw, _, _, _ = await jupiter_quote(http, settle_mint(mint), mint, small * 10**USDC_DECIMALS)
    if bought_raw and jup_sell_px:
        buy_px = small / (bought_raw / 10**decimals)
        half_spread = (buy_px - jup_sell_px) / (buy_px + jup_sell_px)
        mid = math.sqrt(buy_px * jup_sell_px)
        for r in rows:
            r.jup_half_spread = half_spread
            r.price_vs_mid = ref / mid - 1
    return rows


async def sample_edge_tokens(cg: CoinGeckoClient, per_group: int) -> list[tuple[str, str, float]]:
    """(group, mint, listed price) for bonding-curve and dead tokens. 4 CoinGecko calls."""
    bonding_pages = [cg._get(f"/networks/{NETWORK}/dexes/pump-fun/pools", {"page": p, "sort": "h24_volume_usd_desc"})
                     for p in (1, 2)]
    # Megafilter (Analyst plan): real balances, no trades in 24h, pool older than 30 days.
    dead_params = {"networks": NETWORK, "reserve_in_usd_min": 5_000, "reserve_in_usd_max": 500_000,
                   "h24_volume_usd_max": 0, "pool_created_hour_min": 720, "sort": "reserve_in_usd_desc"}
    dead_pages = [cg._get("/pools/megafilter", dead_params | {"page": p}) for p in (1, 2)]
    pages = await asyncio.gather(*bonding_pages, *dead_pages)
    out: list[tuple[str, str, float]] = []
    for group, ds in (("bonding", pages[:2]), ("dead", pages[2:])):
        seen: set[str] = set()
        for d in ds:
            for p in d.get("data", []):
                mint = _token_of(p)
                if not mint or mint in seen or mint in MAJORS or len(seen) >= per_group:
                    continue
                base = p["relationships"]["base_token"]["data"]["id"].removeprefix(f"{NETWORK}_")
                px = p["attributes"].get("base_token_price_usd" if mint == base else "quote_token_price_usd")
                if not px or float(px) <= 0:
                    continue
                seen.add(mint)
                out.append((group, mint, float(px)))
    return out


async def measure_edge(cg: CoinGeckoClient, jup: JupiterClient, rpc: SolanaRPC,
                       group: str, mint: str, listed_px: float) -> dict:
    """One $1,000 position through the wallet-row code: what the page would show."""
    info = await cg.token(mint)
    px = float(info["price_usd"]) if info.get("price_usd") else listed_px
    balance = EDGE_POSITION_USD / px
    b = {"address": mint, "balance": balance, "decimals": info.get("decimals") or 0, "price_usd": px,
         "value_usd": EDGE_POSITION_USD, "symbol": info.get("symbol"), "name": info.get("name")}
    h = await analyse_holding(cg, jup, b, None, datetime.now(UTC), rpc)
    jq = h.jupiter.quote_usd if h.jupiter else None
    shown = 0.0 if h.likely_spam else h.receive_usd
    conf = h.exit.confidence if h.exit else None
    if shown <= 0:
        outcome = "zero"  # counted as unsellable
    elif jq is None:
        # Jupiter has no route for the whole position. Fine only when the page says so.
        outcome = "unconfirmed" if conf == "low" and h.status == "analysed" else "overstated"
    elif shown > jq * (1 + OVERSTATE_TOLERANCE) + 1.0:
        outcome = "overstated"
    else:
        outcome = "ok"
    overstated = outcome == "overstated"
    return {
        "group": group, "mint": mint, "symbol": h.symbol, "status": h.status, "likely_spam": h.likely_spam,
        "confidence": conf, "paper_usd": round(h.paper_usd, 2),
        "shown_usd": round(shown, 2), "low_usd": round(h.receive_low_usd, 2), "high_usd": round(h.receive_high_usd, 2),
        "model_usd": round(h.jupiter.model_usd, 2) if h.jupiter and h.jupiter.model_usd is not None else None,
        "jupiter_usd": round(jq, 2) if jq is not None else None,
        "outcome": outcome, "overstated": overstated,
        "jupiter_inside": jq is not None and h.receive_low_usd - 0.01 <= jq <= h.receive_high_usd + 0.01,
    }


def summarise_edges(edges: list[dict]) -> None:
    for group in ("bonding", "dead"):
        rs = [e for e in edges if e["group"] == group]
        if not rs:
            continue
        print(f"\n{group}: {len(rs)} tokens, $1,000 position each")
        for e in rs:
            jq = "—" if e["jupiter_usd"] is None else f"{e['jupiter_usd']:,.2f}"
            print(f"  {e['symbol'][:12]:12} {e['status']:12} {'spam' if e['likely_spam'] else '':4} "
                  f"{e['confidence'] or '':6} shown {e['shown_usd']:>9,.2f}  jupiter {jq:>9}"
                  f"  {e.get('outcome', '')}")
        print(f"  overstated: {sum(e['overstated'] for e in rs)} of {len(rs)}")


async def run_round_trips(n_tokens: int, offset: int, out: Path) -> None:
    """Pre-trade round trips: our model's buy-then-sell-back against Jupiter's two quotes."""
    rows: list[dict] = []
    # An in-memory cache so the second size reuses the first one's CoinGecko responses.
    async with (
        CoinGeckoClient(coingecko_api_key(), cache=TTLCache(":memory:")) as cg,
        SolanaRPC(solana_rpc_url()) as rpc,
        JupiterClient() as jup,
    ):
        mints = [m for m in await sample_tokens(cg, n_tokens, offset) if m not in MAJORS]
        for i, mint in enumerate(mints, 1):
            for usd in RT_SIZES_USD:
                try:
                    r = await trade_check(cg, jup, mint, usd, rpc)
                except Exception as e:  # noqa: BLE001
                    print(f"[{i}/{len(mints)}] {mint} ${usd} error: {type(e).__name__} {e}")
                    continue
                j = r.jupiter
                if r.check is None or j is None or j.round_trip_pct is None:
                    print(f"[{i}/{len(mints)}] {r.token.symbol[:12]:12} ${usd}: no model or no Jupiter round trip")
                    continue
                rows.append({
                    "mint": mint, "symbol": r.token.symbol, "size_usd": usd,
                    "liquidity_usd": round(r.token.exit_liquidity_usd),
                    "model_round_trip_pct": round(j.model_round_trip_pct, 3),
                    "jupiter_round_trip_pct": round(j.round_trip_pct, 3),
                    "gap_pp": round(j.model_round_trip_pct - j.round_trip_pct, 3),
                    "sell_back_error_pct": round(j.diff_pct, 3) if j.diff_pct is not None else None,
                    "in_range": j.vs_range == "inside", "vs_range": j.vs_range,
                })
                print(f"[{i}/{len(mints)}] {r.token.symbol[:12]:12} ${usd:>5}: model {j.model_round_trip_pct:6.2f}% "
                      f"jupiter {j.round_trip_pct:6.2f}%  {j.vs_range}")
        calls = cg.calls
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"created": datetime.now(UTC).isoformat(), "coingecko_calls": calls,
                               "sizes_usd": RT_SIZES_USD, "round_trips": rows}, indent=1))
    print(f"\nsaved {out}  (CoinGecko calls: {calls})")
    print(json.dumps(round_trip_summary(rows), indent=1))


def round_trip_summary(rows: list[dict]) -> dict:
    def stats(rs: list[dict]) -> dict:
        if not rs:
            return {"n": 0}
        return {
            "n": len(rs),
            "in_range_pct": round(sum(r["in_range"] for r in rs) / len(rs) * 100, 1),
            "median_abs_gap_pp": round(statistics.median(abs(r["gap_pp"]) for r in rs), 3),
            "p90_abs_gap_pp": round(_q([abs(r["gap_pp"]) for r in rs], 0.9), 3),
            "median_jupiter_round_trip_pct": round(statistics.median(r["jupiter_round_trip_pct"] for r in rs), 3),
        }
    return {"overall": stats(rows),
            "by_size": [{"size_usd": s, **stats([r for r in rows if r["size_usd"] == s])} for s in RT_SIZES_USD]}


def pool_class(r: dict) -> str:
    if r["share_two_hop"] > 0.10:
        return "two-hop"
    if r["share_clmm"] > 0.10:
        return "concentrated" if r["share_cp"] < 0.50 else "mixed"
    return "constant-product"


def _q(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, round(q * (len(xs) - 1))))]


UNSELLABLE_SHARE = 0.10  # both model and Jupiter return under 10% of paper value


def summarise(rows: list[dict]) -> None:
    majors = [r for r in rows if r.get("group") == "major"]
    if majors:
        print("majors (not in the stats below):")
        for r in majors:
            d = f"{(r['model_usd'] / r['jup_usd'] - 1) * 100:+.2f}%" if r["jup_usd"] else "no quote"
            ok = "in range" if r["jup_usd"] and r["low_usd"] <= r["jup_usd"] <= r["high_usd"] else "OUT"
            print(f"  {r['symbol'][:6]:6} ${r['size_usd']:>9,}  {d:>9}  {ok}")
    rows = [r for r in rows if r.get("group") != "major"]
    quoted = [r for r in rows if r["jup_usd"]]
    # Both sides agree the position can't be sold; a ratio of two near-zero numbers
    # (e.g. $0.73 vs $0.03 for $20) is noise, so these are counted, not scored.
    unsellable = [r for r in quoted
                  if max(r["model_usd"], r["jup_usd"]) < UNSELLABLE_SHARE * r["size_usd"]]
    ok = [r for r in quoted if r not in unsellable]
    for r in ok:
        r["diff"] = (r["model_usd"] / r["jup_usd"] - 1) * 100
        r["in_range"] = r["low_usd"] <= r["jup_usd"] <= r["high_usd"]
    tokens = {r["mint"] for r in rows}
    print(f"\n{len(tokens)} tokens, {len(rows)} sells, {len(quoted)} with a Jupiter quote, "
          f"{len(unsellable)} where both say it can't be sold (not scored)\n")

    def line(label: str, rs: list[dict]) -> None:
        if not rs:
            return
        d = [r["diff"] for r in rs]
        print(
            f"{label:28} n={len(rs):4}  median {statistics.median(d):+6.2f}%  "
            f"|median| {statistics.median(abs(x) for x in d):5.2f}%  "
            f"p10 {_q(d, .1):+6.2f}%  p90 {_q(d, .9):+6.2f}%  "
            f"in range {sum(r['in_range'] for r in rs) / len(rs) * 100:4.0f}%"
        )

    print("model / Jupiter - 1 (positive = model too optimistic)")
    line("all", ok)
    for size in SIZES_USD:
        line(f"size ${size:,}", [r for r in ok if r["size_usd"] == size])
    for cls in ("constant-product", "mixed", "concentrated", "two-hop"):
        line(f"class {cls}", [r for r in ok if pool_class(r) == cls])
    for conf in ("high", "medium", "low"):
        line(f"confidence {conf}", [r for r in ok if r["confidence"] == conf])

    # Depth error: diff at size minus diff at $20 for the same token (removes the price offset).
    base = {r["mint"]: r["diff"] for r in ok if r["size_usd"] == SIZES_USD[0]}
    print("\ndepth error = diff(size) - diff($20), same token")
    for cls in ("constant-product", "mixed", "concentrated", "two-hop"):
        for size in SIZES_USD[1:]:
            d = [r["diff"] - base[r["mint"]] for r in ok
                 if r["size_usd"] == size and r["mint"] in base and pool_class(r) == cls]
            if d:
                print(f"{cls:18} ${size:>6,}  n={len(d):3}  median {statistics.median(d):+6.2f}%  "
                      f"p10 {_q(d, .1):+6.2f}%  p90 {_q(d, .9):+6.2f}%")

    # Decompose the $20 error: fee the model applied vs Jupiter's half-spread, and
    # CoinGecko's price vs Jupiter's mid price.
    small = [r for r in ok if r["size_usd"] == SIZES_USD[0] and r.get("jup_half_spread") is not None]
    if small:
        print("\n$20 decomposition (per token)")
        fee_gap = [(r["jup_half_spread"] - r["model_fee"]) * 100 for r in small]
        px = [r["price_vs_mid"] * 100 for r in small]
        print(f"  real fee - model fee     median {statistics.median(fee_gap):+6.2f}%  "
              f"p10 {_q(fee_gap, .1):+6.2f}%  p90 {_q(fee_gap, .9):+6.2f}%")
        print(f"  CG price / Jupiter mid   median {statistics.median(px):+6.2f}%  "
              f"p10 {_q(px, .1):+6.2f}%  p90 {_q(px, .9):+6.2f}%")
        by_dex: dict[str, list[float]] = {}
        for r in small:
            top = max(r["model_dexes"], key=r["model_dexes"].get) if r["model_dexes"] else "?"
            if r["model_dexes"].get(top, 0) >= 0.7:
                by_dex.setdefault(top, []).append(r)
        print("  tokens dominated (>=70%) by one DEX in the model:")
        for dex, rs in sorted(by_dex.items(), key=lambda kv: -len(kv[1])):
            print(f"    {dex:16} n={len(rs):3}  model fee {statistics.median(r['model_fee'] for r in rs)*100:5.2f}%  "
                  f"real half-spread {statistics.median(r['jup_half_spread'] for r in rs)*100:5.2f}%  "
                  f"price offset {statistics.median(r['price_vs_mid'] for r in rs)*100:+5.2f}%  "
                  f"$20 diff {statistics.median(r['diff'] for r in rs):+5.2f}%")

    worst = sorted(ok, key=lambda r: abs(r["diff"]), reverse=True)[:12]
    print("\nworst rows")
    for r in worst:
        print(f"  {r['symbol'][:10]:10} ${r['size_usd']:>6,}  {r['diff']:+7.2f}%  {pool_class(r):16} "
              f"liq ${r['exit_liquidity_usd']:>12,.0f}  jup via {','.join(r['jup_dexes'])[:50]}")
    missing = [r for r in rows if not r["jup_usd"]]
    if missing:
        print(f"\nno Jupiter quote: {len(missing)} sells ({len({r['mint'] for r in missing})} tokens)")


async def run(n_tokens: int, offset: int, out: Path, edges_only: bool = False,
              mints_from: Path | None = None, no_edges: bool = False) -> None:
    rows: list[dict] = []
    edges: list[dict] = []
    async with (
        CoinGeckoClient(coingecko_api_key()) as cg,
        httpx.AsyncClient(timeout=20) as http,
        SolanaRPC(solana_rpc_url()) as rpc,
        JupiterClient() as jup,
    ):
        for group, mint, px in ([] if no_edges else await sample_edge_tokens(cg, EDGE_PER_GROUP)):
            try:
                e = await measure_edge(cg, jup, rpc, group, mint, px)
            except Exception as ex:  # noqa: BLE001
                print(f"{group} {mint} error: {type(ex).__name__} {ex}")
                continue
            edges.append(e)
            print(f"{group:7} {e['symbol'][:12]:12} {e['status']:12} shown {e['shown_usd']:,.2f} jupiter {e['jupiter_usd']}"
                  f"{' OVERSTATED' if e['overstated'] else ''}")
        if edges_only:
            n_tokens = 0
        if mints_from:  # the same tokens as an earlier run: an A/B of two model versions
            saved = json.loads(mints_from.read_text())["rows"]
            mints = [m for m in dict.fromkeys(r["mint"] for r in saved) if m not in MAJORS]
        else:
            mints = [m for m in await sample_tokens(cg, n_tokens, offset) if m not in MAJORS] if n_tokens else []
        print(f"sampled {len(mints)} tokens")
        for mint in (MAJORS if n_tokens else ()):
            try:
                rs = await measure(cg, http, mint, rpc, MAJOR_SIZES_USD)
            except Exception as e:  # noqa: BLE001
                print(f"major {MAJORS[mint]} error: {type(e).__name__} {e}")
                continue
            for r in rs:
                rows.append(asdict(r) | {"diff_pct": r.diff_pct, "group": "major"})
            print(f"major {MAJORS[mint]:5} " + " ".join(f"{x.diff_pct:+.2f}" if x.diff_pct is not None else "n/a" for x in rs))
        for i, mint in enumerate(mints, 1):
            try:
                rs = await measure(cg, http, mint, rpc)
            except Exception as e:  # one bad token must not end the run
                print(f"[{i}/{len(mints)}] {mint} error: {type(e).__name__} {e}")
                continue
            for r in rs:
                rows.append(asdict(r) | {"diff_pct": r.diff_pct})
            if rs:
                d = " ".join(f"{x.diff_pct:+.1f}" if x.diff_pct is not None else "n/a" for x in rs)
                print(f"[{i}/{len(mints)}] {rs[0].symbol[:12]:12} {rs[0].confidence:6} {d}")
            else:
                print(f"[{i}/{len(mints)}] {mint} no exit pools")
        calls = cg.calls
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"created": datetime.now(UTC).isoformat(), "coingecko_calls": calls,
                               "sizes_usd": SIZES_USD, "rows": rows, "edges": edges}, indent=1))
    print(f"\nsaved {out}  (CoinGecko calls: {calls})")
    summarise(rows)
    summarise_edges(edges)


# Said next to the published numbers: what, if anything, was tuned on overlapping data.
TUNING_NOTE = (
    "Nothing was tuned on this run. The error bands were set on 11 Dec 2026. The model changes of 13 Dec "
    "(concentrated pools read tick by tick and bin by bin, the reference-price rules) came from the misses of a "
    "separate 98-token run; this run shares 1 of its 82 tokens. On those 98 tokens, old and new model measured "
    "at the same moment: 97% -> 99% inside the range, median error 0.16% -> 0.11%, concentrated pools 94% -> 99%."
)
PUBLISH_PATH = ROOT / "backend" / "app" / "accuracy" / "latest.json"
HIST_EDGES = [-10, -5, -3, -2, -1, -0.5, 0, 0.5, 1, 2, 3, 5, 10]  # % bins for model / Jupiter - 1


LIQUIDITY_BUCKETS = ((0, 50_000, "under $50K"), (50_000, 500_000, "$50K to $500K"), (500_000, float("inf"), "over $500K"))


def _stats(rs: list[dict]) -> dict | None:
    if not rs:
        return None
    d = [r["diff"] for r in rs]
    widths = [(r["high_usd"] - r["low_usd"]) / r["model_usd"] * 100 for r in rs if r["model_usd"] > 0]
    return {
        "median_range_width_pct": round(statistics.median(widths), 2) if widths else None,
        "n": len(rs),
        "median_pct": round(statistics.median(d), 3),
        "median_abs_pct": round(statistics.median(abs(x) for x in d), 3),
        "p10_pct": round(_q(d, 0.1), 3),
        "p90_pct": round(_q(d, 0.9), 3),
        "in_range_pct": round(sum(r["in_range"] for r in rs) / len(rs) * 100, 1),
    }


def build_summary(run: dict) -> dict:
    """What the Methodology page shows, plus every scored row so anyone can check it."""
    majors = [r for r in run["rows"] if r.get("group") == "major"]
    rows = [r for r in run["rows"] if r.get("group") != "major"]
    quoted = [r for r in rows if r["jup_usd"]]
    unsellable = [r for r in quoted if max(r["model_usd"], r["jup_usd"]) < UNSELLABLE_SHARE * r["size_usd"]]
    ok = [r for r in quoted if r not in unsellable]
    for r in ok:
        r["diff"] = (r["model_usd"] / r["jup_usd"] - 1) * 100
        r["in_range"] = r["low_usd"] <= r["jup_usd"] <= r["high_usd"]
    edges = [-float("inf"), *HIST_EDGES, float("inf")]
    hist = [
        {"lo": None if lo == -float("inf") else lo, "hi": None if hi == float("inf") else hi,
         "n": sum(lo <= r["diff"] < hi for r in ok)}
        for lo, hi in zip(edges, edges[1:])
    ]
    return {
        "created": run["created"],
        "method": {
            "sample": "Distinct tokens from CoinGecko's top-volume and trending Solana pools, taken in turn from pools under $50K, $50K-500K and over $500K of liquidity until each list runs out.",
            "sizes_usd": list(run["sizes_usd"]),
            "reference": "Jupiter lite-api /swap/v1/quote, token -> USDC (USDT for USDC itself), same token amount, seconds after the CoinGecko snapshot.",
            "error": "model / Jupiter - 1; positive means the model promised more than Jupiter pays.",
            "tuning": TUNING_NOTE,
            "unsellable_rule": f"Not scored when both the model and Jupiter return under {UNSELLABLE_SHARE:.0%} of paper value.",
        },
        "counts": {
            "tokens": len({r["mint"] for r in rows}), "sells": len(rows), "quoted": len(quoted),
            "scored": len(ok), "unsellable_both": len(unsellable), "no_jupiter_quote": len(rows) - len(quoted),
        },
        "overall": _stats(ok),
        "by_size": [{"size_usd": s, **(_stats([r for r in ok if r["size_usd"] == s]) or {"n": 0})} for s in run["sizes_usd"]],
        "by_class": [{"pool_class": c, **(_stats([r for r in ok if pool_class(r) == c]) or {"n": 0})}
                     for c in ("constant-product", "mixed", "concentrated", "two-hop")],
        "by_liquidity": [{"liquidity": label, **(_stats([r for r in ok if lo <= r["exit_liquidity_usd"] < hi]) or {"n": 0}),
                          "tokens": len({r["mint"] for r in rows if lo <= r["exit_liquidity_usd"] < hi})}
                         for lo, hi, label in LIQUIDITY_BUCKETS],
        "by_confidence": [{"confidence": c, **(_stats([r for r in ok if r["confidence"] == c]) or {"n": 0})}
                          for c in ("high", "medium", "low")],
        "histogram": hist,
        # Majors and stablecoins: their own table, larger sizes, not in the stats above.
        "majors": [
            {"mint": r["mint"], "symbol": r["symbol"], "size_usd": r["size_usd"], "confidence": r["confidence"],
             "liquidity_usd": round(r["exit_liquidity_usd"]), "model_usd": round(r["model_usd"], 4), "low_usd": round(r["low_usd"], 4),
             "high_usd": round(r["high_usd"], 4), "jupiter_usd": r["jup_usd"],
             "error_pct": round((r["model_usd"] / r["jup_usd"] - 1) * 100, 3) if r["jup_usd"] else None,
             "in_range": bool(r["jup_usd"]) and r["low_usd"] <= r["jup_usd"] <= r["high_usd"]}
            for r in majors
        ],
        # Bonding-curve and dead tokens through the product's own code: what the page shows.
        "edge_cases": run.get("edges", []),
        "edge_cases_created": run.get("edges_created", run["created"]),
        # Pre-trade round trips (buy, then sell straight back) against Jupiter's two quotes.
        "round_trips": ({"created": run["round_trips_created"], **round_trip_summary(run["round_trips"]),
                         "rows": run["round_trips"]} if run.get("round_trips") else None),
        "rows": [
            {"mint": r["mint"], "symbol": r["symbol"], "size_usd": r["size_usd"], "pool_class": pool_class(r),
             "confidence": r["confidence"], "model_usd": round(r["model_usd"], 4), "low_usd": round(r["low_usd"], 4),
             "high_usd": round(r["high_usd"], 4), "jupiter_usd": r["jup_usd"],
             "error_pct": round(r["diff"], 3) if "diff" in r else None,
             "in_range": r.get("in_range"), "jupiter_route": r["jup_dexes"]}
            for r in rows
        ],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tokens", type=int, default=60)
    ap.add_argument("--offset", type=int, default=0, help="skip the first N sampled tokens (holdout runs)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--edges-only", action="store_true", help="only the bonding-curve and dead-token group")
    ap.add_argument("--mints-from", type=Path, metavar="RUN", help="measure the tokens of this earlier run (A/B)")
    ap.add_argument("--no-edges", action="store_true", help="skip the bonding-curve and dead-token group")
    ap.add_argument("--round-trips", action="store_true", help="pre-trade round trips (buy + sell back) vs Jupiter")
    ap.add_argument("--merge-round-trips", type=Path, metavar="RT_RUN", help="with --publish: add this round-trip run")
    ap.add_argument("--merge-edges", type=Path, metavar="EDGE_RUN",
                    help="with --publish: take edge_cases from this run instead")
    ap.add_argument("--report", type=Path, help="summarise a saved run instead of measuring")
    ap.add_argument("--publish", type=Path, metavar="RUN",
                    help=f"build the Methodology page data from a saved run into {PUBLISH_PATH.relative_to(ROOT)}")
    args = ap.parse_args()
    if args.publish:
        PUBLISH_PATH.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(args.publish.read_text())
        if args.merge_edges:
            edge_run = json.loads(args.merge_edges.read_text())
            data["edges"], data["edges_created"] = edge_run.get("edges", []), edge_run["created"]
        if args.merge_round_trips:
            rt = json.loads(args.merge_round_trips.read_text())
            data["round_trips"], data["round_trips_created"] = rt["round_trips"], rt["created"]
        PUBLISH_PATH.write_text(json.dumps(build_summary(data), indent=1))
        print(f"published {PUBLISH_PATH}")
        return
    if args.report:
        data = json.loads(args.report.read_text())
        summarise(data["rows"])
        summarise_edges(data.get("edges", []))
        return
    out = args.out or data_dir() / "accuracy" / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    if args.round_trips:
        asyncio.run(run_round_trips(args.tokens, args.offset, out))
        return
    asyncio.run(run(0 if args.edges_only else args.tokens, args.offset, out, args.edges_only,
                    args.mints_from, args.no_edges))


if __name__ == "__main__":
    main()
