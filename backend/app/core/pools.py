"""Turn CoinGecko pool responses into exit-model Pools. Pure functions, no I/O."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from app.core.exit_model import Pool, anchored_pool

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
NATIVE_SOL = "11111111111111111111111111111111"  # how wallet balances report native SOL
QUOTE_MINTS = frozenset({SOL, USDC, USDT})
STABLE_MINTS = frozenset({USDC, USDT})
# Held as-is in a portfolio: their exit is not what TrueExit measures.
CASH_MINTS = frozenset({SOL, NATIVE_SOL, USDC, USDT})

# Liquid tokens many small caps are paired against instead of SOL/USDC (e.g. new
# pump.fun coins trade against PUMP). Selling through them is a two-hop route; the
# second hop is not modelled, so such pools lower confidence. Mints verified via
# CoinGecko; each had $3M+ of DEX liquidity when added.
INTERMEDIATE_MINTS = frozenset({
    "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn",  # PUMP
    "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB",  # USD1
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",  # JUP
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",  # JitoSOL
})
EXIT_MINTS = QUOTE_MINTS | INTERMEDIATE_MINTS

# Pool prices in CoinGecko snapshots lag the market. A pool within this factor of
# the market price is live: we keep its depth and re-centre it on the market price.
# Beyond it the pool is dead (e.g. a CLMM pool whose price left its range long ago;
# seen 100-5000x off on live data) and cannot absorb a sell.
DEAD_POOL_PRICE_FACTOR = 1.5

# Default swap fees when CoinGecko reports no pool_fee_percentage.
# A fee written in the pool name (e.g. "WIF / SOL 1%") takes precedence.
DEFAULT_FEES = {
    "raydium": 0.0025,  # Raydium AMM v4
    "raydium-clmm": 0.0025,
    "orca": 0.003,
    "meteora": 0.0025,
    "pumpswap": 0.0025,
}
FALLBACK_FEE = 0.003

# Only DEXes known to be constant-product get the exact formula; anything else
# (CLMM, DLMM, unknown) is treated as an approximation with lower confidence.
CONSTANT_PRODUCT_DEXES = frozenset({"raydium", "pumpswap"})
# Bonding curves (pre-migration launchpads) are not pools the model can price.
EXCLUDED_DEXES = frozenset({"pump-fun"})


def _token_id(rel: dict, side: str) -> str:
    return rel[side]["data"]["id"].removeprefix("solana_")


def exit_side(pool: dict, mint: str) -> str | None:
    """The mint the token can be sold into in this pool (see EXIT_MINTS), or None."""
    rel = pool["relationships"]
    base, quote = _token_id(rel, "base_token"), _token_id(rel, "quote_token")
    if base == mint and quote in EXIT_MINTS:
        return quote
    if quote == mint and base in EXIT_MINTS:
        return base
    return None


def exit_pool_addresses(listing: list[dict], mint: str, limit: int = 30) -> list[str]:
    """Addresses of pools where `mint` can be sold into an exit token."""
    return [p["attributes"]["address"] for p in listing if exit_side(p, mint)][:limit]


def pool_fee(attrs: dict, dex: str) -> tuple[float, str]:
    """Swap fee as a fraction and where it came from."""
    if attrs.get("pool_fee_percentage") is not None:
        return float(attrs["pool_fee_percentage"]) / 100, "coingecko"
    m = re.search(r"(\d+(?:\.\d+)?)%", attrs.get("name", ""))
    if m:
        return float(m.group(1)) / 100, "pool name"
    if dex in DEFAULT_FEES:
        return DEFAULT_FEES[dex], "dex default"
    return FALLBACK_FEE, "fallback"


@dataclass(frozen=True)
class BuiltPool:
    pool: Pool
    fee_source: str
    via: str  # mint received from this pool: SOL/USDC/USDT, or an intermediate
    price_drift: float = 0.0  # reported pool price / market price - 1, before re-centring

    @property
    def two_hop(self) -> bool:
        return self.via in INTERMEDIATE_MINTS

    @property
    def spot_price_usd(self) -> float:
        p = self.pool
        return p.quote_reserve / p.token_reserve * p.quote_price_usd if p.token_reserve else 0.0


def build_pools(detail: list[dict], mint: str) -> list[BuiltPool]:
    """Build anchored Pools from /pools/multi responses (with include_composition)."""
    out: list[BuiltPool] = []
    for p in detail:
        a = p["attributes"]
        dex = p["relationships"]["dex"]["data"]["id"]
        via = exit_side(p, mint)
        if dex in EXCLUDED_DEXES or a.get("base_token_balance") is None or not via:
            continue
        base_is_token = _token_id(p["relationships"], "base_token") == mint
        tok_bal = float(a["base_token_balance"] if base_is_token else a["quote_token_balance"])
        q_bal = float(a["quote_token_balance"] if base_is_token else a["base_token_balance"])
        q_price = float(a["quote_token_price_usd"] if base_is_token else a["base_token_price_usd"])
        tok_in_quote = float(
            a["base_token_price_quote_token"] if base_is_token else a["quote_token_price_base_token"]
        )
        fee, fee_src = pool_fee(a, dex)
        pool = anchored_pool(
            a["address"], dex, tok_bal, q_bal, tok_in_quote, q_price, fee,
            concentrated=dex not in CONSTANT_PRODUCT_DEXES,
        )
        out.append(BuiltPool(pool, fee_src, via))
    return out


def _recentre(pool: Pool, price_usd: float) -> Pool:
    """Same pool depth, spot price moved to `price_usd`."""
    price_in_quote = price_usd / pool.quote_price_usd
    if pool.concentrated:
        value_quote = pool.quote_reserve * 2  # virtual 50/50 pool: keep its total value
        return replace(pool, token_reserve=value_quote / 2 / price_in_quote, quote_reserve=value_quote / 2)
    k = pool.token_reserve * pool.quote_reserve
    return replace(pool, token_reserve=math.sqrt(k / price_in_quote), quote_reserve=math.sqrt(k * price_in_quote))


def liquidity_weighted_median_price(pools: list[BuiltPool]) -> float:
    priced = sorted((b.spot_price_usd, b.pool.liquidity_usd) for b in pools if b.spot_price_usd > 0)
    total = sum(w for _, w in priced)
    if total <= 0:
        return 0.0
    acc = 0.0
    for price, w in priced:
        acc += w
        if acc >= total / 2:
            return price
    return priced[-1][0]


def reconcile_prices(
    pools: list[BuiltPool],
    market_price_usd: float | None,
    dead_factor: float = DEAD_POOL_PRICE_FACTOR,
) -> list[BuiltPool]:
    """Drop dead pools and re-centre live ones on the market price.

    Falls back to the liquidity-weighted median pool price when CoinGecko has no
    market price for the token.
    """
    usable = [b for b in pools if b.pool.token_reserve > 0 and b.pool.quote_reserve > 0]
    ref = market_price_usd if market_price_usd and market_price_usd > 0 else liquidity_weighted_median_price(usable)
    if ref <= 0:
        return []
    out: list[BuiltPool] = []
    for b in usable:
        ratio = b.spot_price_usd / ref
        if not 1 / dead_factor <= ratio <= dead_factor:
            continue
        out.append(replace(b, pool=_recentre(b.pool, ref), price_drift=ratio - 1))
    return out
