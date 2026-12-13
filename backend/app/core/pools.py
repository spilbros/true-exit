"""Turn CoinGecko pool responses into exit-model Pools. Pure functions, no I/O."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from app.core.exit_model import Pool, anchored_pool, book_pool, curve_steps, reprice, scaled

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
# CoinGecko; each had $3M+ of DEX liquidity when added. Pools paired with any other
# token are used too, with a wider error band (BuiltPool.unknown_via).
INTERMEDIATE_MINTS = frozenset({
    "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn",  # PUMP
    "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB",  # USD1
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",  # JUP
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn",  # JitoSOL
})
EXIT_MINTS = QUOTE_MINTS | INTERMEDIATE_MINTS
# Selling into a pair token means a second swap, from it into SOL/USDC, which pays its
# own pool fee and spread. Measured on the 11 Dec 2026 accuracy run: Jupiter's all-in
# cost on two-hop tokens (half the $20 buy/sell spread) was 0.62% against 0.30% of
# first-pool fees; for direct SOL/USDC pools the two agree within 0.07%.
SECOND_HOP_FEE = 0.003
# A pair token with this much DEX liquidity of its own is treated like a vetted
# intermediate: the second hop is not where the cost is.
LIQUID_VIA_USD = 1_000_000
# A pool paired with an unchecked token whose pair side is worth this many times the
# side being sold is pricing that token off itself: IOTA / SOL held $13.9M of IOTA
# against 301 SOL (11 Dec 2026), so a SOL seller would be paid in a token nobody buys.
MAX_UNVETTED_IMBALANCE = 20.0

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
    "pumpswap": 0.003,  # flat rate; canonical pools use PUMPSWAP_TIERS_* (see pumpswap_fee)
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
    """The mint the token can be sold into in this pool, or None.

    Any pair token counts: small caps are often paired with another small token
    of the same family (seen: si.gov / SI, Rari / RACE) and routers sell through
    it. Pools whose pair token CoinGecko can't price drop out later (no USD value).
    """
    rel = pool["relationships"]
    base, quote = _token_id(rel, "base_token"), _token_id(rel, "quote_token")
    if base == quote:
        return None
    if base == mint:
        return quote
    if quote == mint:
        return base
    return None


def exit_pool_addresses(listing: list[dict], mint: str, limit: int = 30) -> list[str]:
    """Addresses of pools where `mint` can be sold into an exit token."""
    return [p["attributes"]["address"] for p in listing if exit_side(p, mint)][:limit]


# PumpSwap fees (pump.fun/docs/fees, updated 7 Dec 2026). Canonical pools (a coin
# that graduated from the pump.fun bonding curve) charge a total fee tiered by
# market cap = token price in the pool's quote asset x 1 billion tokens; every
# other PumpSwap pool charges a flat 0.30%. Rows: (market cap upper bound, total fee).
PUMPSWAP_TIERS_SOL = (
    (420, 0.0125), (1470, 0.012), (2460, 0.0115), (3440, 0.011), (4420, 0.0105),
    (9820, 0.010), (14740, 0.0095), (19650, 0.009), (24560, 0.0085), (29470, 0.008),
    (34380, 0.0075), (39300, 0.007), (44210, 0.0065), (49120, 0.006), (54030, 0.0055),
    (58940, 0.00525), (63860, 0.005), (68770, 0.00475), (73681, 0.0045), (78590, 0.00425),
    (83500, 0.004), (88400, 0.00375), (93330, 0.0035), (98240, 0.00325), (math.inf, 0.003),
)
PUMPSWAP_TIERS_USDC = (
    (59_000, 0.0125), (300_000, 0.012), (500_000, 0.0115), (700_000, 0.011), (900_000, 0.0105),
    (2_000_000, 0.010), (3_000_000, 0.0095), (4_000_000, 0.009), (5_000_000, 0.0085),
    (6_000_000, 0.008), (7_000_000, 0.0075), (8_000_000, 0.007), (9_000_000, 0.0065),
    (10_000_000, 0.006), (11_000_000, 0.0055), (12_000_000, 0.0053), (13_000_000, 0.005),
    (14_000_000, 0.0048), (15_000_000, 0.0045), (16_000_000, 0.0043), (17_000_000, 0.004),
    (18_000_000, 0.0038), (19_000_000, 0.0035), (20_000_000, 0.0033), (math.inf, 0.003),
)
PUMPSWAP_FLAT_FEE = 0.003
PUMP_SUPPLY = 1_000_000_000


def pumpswap_fee(
    mint: str, quote_mint: str, price_in_quote: float, canonical: bool | None = None
) -> tuple[float, str]:
    """Total PumpSwap fee for selling `mint` into `quote_mint`.

    Canonical pools (pump.fun graduates trading against SOL or USDC) pay tiered fees.
    `canonical` comes from the pool account (coin creator set) when it was read
    on-chain; without it we guess from the vanity "pump" mint suffix, which misses
    older pump.fun coins.
    """
    tiers = {SOL: PUMPSWAP_TIERS_SOL, USDC: PUMPSWAP_TIERS_USDC}.get(quote_mint)
    if canonical is None:
        canonical = mint.endswith("pump")
    if tiers is None or not canonical or price_in_quote <= 0:
        return PUMPSWAP_FLAT_FEE, "pumpswap flat"
    mcap = price_in_quote * PUMP_SUPPLY
    return next(fee for bound, fee in tiers if mcap < bound), "pumpswap tier"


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
    via_liquidity_usd: float | None = None  # pair token's own DEX liquidity, when looked up
    onchain: bool = False  # reserves (and Raydium's fee) read from the pool's vaults, not CoinGecko
    locked_pct: float | None = None  # share of LP locked or burned (CoinGecko, daily); None: unknown

    @property
    def two_hop(self) -> bool:
        """Sold into something other than SOL/USDC/USDT: a second swap is needed."""
        return self.via not in QUOTE_MINTS

    @property
    def unknown_via(self) -> bool:
        """Second hop through a thin or unchecked token (outside the vetted list and
        under LIQUID_VIA_USD of its own liquidity): its depth is unknown."""
        return self.via not in EXIT_MINTS and (self.via_liquidity_usd or 0.0) < LIQUID_VIA_USD

    @property
    def spot_price_usd(self) -> float:
        p = self.pool
        return p.quote_reserve / p.token_reserve * p.quote_price_usd if p.token_reserve else 0.0


def _num(v: object) -> float | None:
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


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
        fields = (
            ("base_token_balance", "quote_token_balance", "quote_token_price_usd", "base_token_price_quote_token")
            if base_is_token else
            ("quote_token_balance", "base_token_balance", "base_token_price_usd", "quote_token_price_base_token")
        )
        values = [_num(a.get(f)) for f in fields]
        if any(v is None for v in values):
            continue  # e.g. a pair token CoinGecko can't price
        tok_bal, q_bal, q_price, tok_in_quote = values
        if via not in EXIT_MINTS and q_bal > MAX_UNVETTED_IMBALANCE * tok_bal * tok_in_quote:
            continue
        fee, fee_src = pool_fee(a, dex)
        if dex == "pumpswap" and fee_src in ("dex default", "fallback"):
            fee, fee_src = pumpswap_fee(mint, via, tok_in_quote)
        pool = anchored_pool(
            a["address"], dex, tok_bal, q_bal, tok_in_quote, q_price, fee,
            concentrated=dex not in CONSTANT_PRODUCT_DEXES,
        )
        out.append(BuiltPool(pool, fee_src, via, locked_pct=_num(a.get("locked_liquidity_percentage"))))
    return out


def with_onchain_reserves(pools: list[BuiltPool], reserves: dict, mint: str) -> list[BuiltPool]:
    """Swap CoinGecko's balance snapshot for live vault reserves where we have them
    (constant-product pools), and on-chain fee and active depth (concentrated ones).

    `reserves` maps pool address -> clients.solana_rpc.Reserves. The pair token's USD
    price stays CoinGecko's (SOL, USDC: deep markets, no lag worth modelling).
    """
    out = []
    for b in pools:
        r = reserves.get(b.pool.address)
        if r is None:
            out.append(b)
            continue
        if r.base_mint == mint and r.quote_mint == b.via:
            tok, quote, v_tok, v_quote = r.base, r.quote, r.virtual_base, r.virtual_quote
        elif r.quote_mint == mint and r.base_mint == b.via:
            tok, quote, v_tok, v_quote = r.quote, r.base, r.virtual_quote, r.virtual_base
        else:
            out.append(b)  # not the pair we think it is: keep the snapshot
            continue
        if b.pool.concentrated:
            if r.bins:
                out.append(_onchain_book(b, r, token_is_base=r.base_mint == mint))
                continue
            if r.tick_range and r.sqrt_price:
                out.append(_onchain_ticks(b, r, token_is_base=r.base_mint == mint))
                continue
            out.append(_onchain_concentrated(b, tok, quote, v_tok, v_quote, r.fee))
            continue
        pool = replace(b.pool, token_reserve=tok, quote_reserve=quote)
        fee_source = b.fee_source
        if b.pool.dex == "pumpswap" and fee_source.startswith("pumpswap"):
            fee, fee_source = pumpswap_fee(mint, b.via, quote / tok, canonical=r.pump_canonical)
            pool = replace(pool, fee=fee)
        if r.fee is not None:  # Raydium keeps its fee in the pool account: authoritative
            pool, fee_source = replace(pool, fee=r.fee), "on-chain"
        out.append(replace(b, pool=pool, fee_source=fee_source, onchain=True))
    return out


MAX_LEVEL_FEE = 0.10  # both DLMM and Whirlpool cap the total fee at 10%


def level_fee(curve, index: int) -> float:
    """Fee where the swap has moved to bin / tick group `index`.

    `curve` (from clients/solana_rpc): [base, control, multiplier, denominator, scale,
    max_va, v_ref, reference index, group size]. va = min(v_ref + |ref - index| * 10,000,
    max_va); fee = base + ceil(control * (va * multiplier)^2 / denominator) / scale.
    """
    base, control, mult, denom, scale, max_va, v_ref, ref, _ = curve
    va = min(v_ref + abs(ref - index) * 10_000, max_va)
    return min(base + -(-control * (va * mult) ** 2 // denom) / scale, MAX_LEVEL_FEE)


def _with_level_fees(levels, fees, pool_fee: float, bids: bool):
    """Fold a per-level fee into each level's price, relative to the pool's own fee: a bid
    pays less per token, an ask asks more."""
    if bids:
        return [(p * (1 - f) / (1 - pool_fee), q) for (p, q), f in zip(levels, fees)]
    return [(p * (1 - pool_fee) / (1 - f), q) for (p, q), f in zip(levels, fees)]


def _onchain_book(b: BuiltPool, r, token_is_base: bool) -> BuiltPool:
    """A Meteora DLMM pool from its bins: each bin a fixed price (quote per base) holding
    some base and some quote. A seller of the base token takes the quote of bins at and
    below the active one; a seller of the quote token takes the base above it.
    `r.bins`: (bin price in quote per base, base amount, quote amount), active bin first
    among `r.active_index`."""
    bins, a = r.bins, r.active_index
    below, above = list(reversed(bins[: a + 1])), bins[a:]  # walking away from the active bin
    if token_is_base:
        bids, bid_bins = [(p, y) for p, _, y, _ in below], below
        asks, ask_bins = [(p, x) for p, x, _, _ in above], above
        spot, tok, quote = bins[a][0], r.base, r.quote
    else:
        bids, bid_bins = [(1 / p, x) for p, x, _, _ in above], above
        asks, ask_bins = [(1 / p, y) for p, _, y, _ in below], below
        spot, tok, quote = 1 / bins[a][0], r.quote, r.base
    # The active bin's price is a mid only when it holds both sides. When it holds one,
    # the nearest level on the other side can sit several bins away: the price a seller
    # meets is the best bid, so the spot is the middle of the best bid and best ask
    # (OPCAT, 13 Dec 2026: the active bin 4% above what a seller could get set the price).
    best_bid = max((p for p, q in bids if q > 0), default=0.0)
    best_ask = min((p for p, t in asks if t > 0), default=0.0)
    if best_bid and best_ask:
        spot = math.sqrt(best_bid * best_ask)
    elif best_bid or best_ask:
        spot = best_bid or best_ask
    fee = r.fee if r.fee is not None else b.pool.fee
    if r.fee_curve:
        fee = level_fee(r.fee_curve, bins[a][3])
        bids = _with_level_fees(bids, [level_fee(r.fee_curve, x[3]) for x in bid_bins], fee, bids=True)
        asks = _with_level_fees(asks, [level_fee(r.fee_curve, x[3]) for x in ask_bins], fee, bids=False)
    pool = book_pool(b.pool.address, b.pool.dex, bids, asks, spot, b.pool.quote_price_usd, fee,
                     tvl_usd=(tok * spot + quote) * b.pool.quote_price_usd)
    if pool.quote_reserve <= 0:
        return replace(b, pool=replace(b.pool, fee=fee), fee_source="on-chain")
    return replace(b, pool=pool, fee_source="on-chain", onchain=True)


def clmm_segments(r, down: bool) -> list[tuple[float, float, float]]:
    """(L, sqrt price from, sqrt price to) ranges walking from the current price down (a
    seller of the base) or up, crossing initialized ticks. Crossing a tick downward
    removes its liquidity_net, upward adds it. Past the fetched tick arrays the walk goes
    on with the liquidity at their edge, to a 60% move (the caller caps the payout at the
    vault): pools with a fine tick spacing (1 tick = 0.01%) would otherwise end within a
    few percent of the price (BIRB, 13 Dec 2026: $7K of a $6M pool)."""
    lo, hi = r.tick_range
    liq, s, cur = float(r.liquidity), r.sqrt_price, r.tick_current
    sqrt_at = lambda t: 1.0001 ** (t / 2)
    out = []
    ticks = list(r.ticks)
    if r.fee_curve:  # an adaptive fee changes at every tick group: cut the curve there too
        g = r.fee_curve[8]
        ticks += [[t, 0] for t in range(lo // g * g, hi + 1, g)]
    if down:
        for t, net in sorted(((t, n) for t, n in ticks if lo <= t <= cur), reverse=True):
            s_t = sqrt_at(t)
            out.append((liq, s, s_t))
            liq, s = liq - net, s_t
        out.append((liq, s, sqrt_at(lo)))
        out.append((liq, sqrt_at(lo), min(sqrt_at(lo), r.sqrt_price * math.sqrt(0.4))))
    else:
        for t, net in sorted((t, n) for t, n in ticks if cur < t <= hi):
            s_t = sqrt_at(t)
            out.append((liq, s, s_t))
            liq, s = liq + net, s_t
        out.append((liq, s, sqrt_at(hi)))
        out.append((liq, sqrt_at(hi), max(sqrt_at(hi), r.sqrt_price * math.sqrt(2.5))))
    return [seg for seg in out if seg[0] > 0 and seg[1] != seg[2]]


def _onchain_ticks(b: BuiltPool, r, token_is_base: bool) -> BuiltPool:
    """A Whirlpool / Raydium CLMM pool from its ticks: the curve on each tick range,
    cut into fixed-price steps, as a book (see exit_model.curve_steps)."""
    down = curve_steps(clmm_segments(r, down=True), r.base_decimals, r.quote_decimals)
    up = curve_steps(clmm_segments(r, down=False), r.base_decimals, r.quote_decimals)
    spot_base = r.sqrt_price ** 2 * 10 ** (r.base_decimals - r.quote_decimals)  # quote per base
    if token_is_base:
        bids, bid_steps = [(dy / dx, dy) for dx, dy, _ in down], down
        asks, ask_steps = [(dy / dx, dx) for dx, dy, _ in up], up
        spot, tok, quote = spot_base, r.base, r.quote
    else:
        bids, bid_steps = [(dx / dy, dx) for dx, dy, _ in up], up
        asks, ask_steps = [(dx / dy, dy) for dx, dy, _ in down], down
        spot, tok, quote = 1 / spot_base, r.quote, r.base
    fee = r.fee if r.fee is not None else b.pool.fee
    if r.fee_curve:
        group = r.fee_curve[8]
        at = lambda s_mid: math.floor(2 * math.log(s_mid) / math.log(1.0001)) // group  # tick group of a step
        fee = level_fee(r.fee_curve, r.tick_current // group)
        bids = _with_level_fees(bids, [level_fee(r.fee_curve, at(x[2])) for x in bid_steps], fee, bids=True)
        asks = _with_level_fees(asks, [level_fee(r.fee_curve, at(x[2])) for x in ask_steps], fee, bids=False)
    pool = book_pool(b.pool.address, b.pool.dex, bids, asks, spot, b.pool.quote_price_usd, fee,
                     tvl_usd=(tok * spot + quote) * b.pool.quote_price_usd)
    if pool.quote_reserve <= 0:
        return replace(b, pool=replace(b.pool, fee=fee), fee_source="on-chain")
    # The curve can't pay out more than the vault holds (ticks we misread, or the edge of the range).
    if pool.quote_reserve > quote or pool.token_cap > tok:
        pool = _capped_book(pool, quote, tok)
    return replace(b, pool=pool, fee_source="on-chain", onchain=True)


def _capped_levels(levels, cap: float) -> list[tuple[float, float]]:
    out, left = [], cap
    for p, q in levels:
        if left <= 0:
            break
        out.append((p, min(q, left)))
        left -= q
    return out


def _capped_book(pool: Pool, quote_cap: float, token_cap: float) -> Pool:
    """No more quote to sellers, or tokens to buyers, than the vaults hold."""
    return book_pool(pool.address, pool.dex, _capped_levels(pool.bids, quote_cap), _capped_levels(pool.asks, token_cap),
                     pool.quote_reserve / pool.token_reserve, pool.quote_price_usd, pool.fee, pool.tvl_usd)


def _onchain_concentrated(b: BuiltPool, tok: float, quote: float, v_tok: float, v_quote: float,
                          fee: float | None) -> BuiltPool:
    """A concentrated pool with its on-chain fee and, where L is known, its active depth.

    Whirlpool / Raydium CLMM: the liquidity L active at the current price gives virtual
    reserves x = L/sqrtP, y = L*sqrtP; x*y=k on them is exact until the price crosses
    into a range with different liquidity, so it stays an approximation for large
    sells. Payout is capped by what the pool really holds. Meteora DLMM: fee only.
    """
    pool = b.pool if fee is None else replace(b.pool, fee=fee)
    fee_source = b.fee_source if fee is None else "on-chain"
    if v_tok <= 0 or v_quote <= 0:
        return replace(b, pool=pool, fee_source=fee_source)
    price_in_quote = v_quote / v_tok
    pool = replace(pool, token_reserve=v_tok, quote_reserve=v_quote, quote_cap=quote, token_cap=tok,
                   tvl_usd=(tok * price_in_quote + quote) * pool.quote_price_usd)
    return replace(b, pool=pool, fee_source=fee_source, onchain=True)


def with_quote_prices(pools: list[BuiltPool], prices: dict[str, float]) -> list[BuiltPool]:
    """Price each pool's pair token at its current USD price where we have one.

    CoinGecko's pool snapshot carries its own quote-token price, which can trail the
    market: SOL at $61.78 in a MAX pool snapshot while SOL traded at $59.5 (10 Dec 2026)
    made a correct SOL amount 3.7% too valuable in dollars.
    """
    return [
        replace(b, pool=replace(b.pool, quote_price_usd=prices[b.via])) if prices.get(b.via) else b
        for b in pools
    ]


# Below this much of the pair token's liquidity outside the pool, the second hop has
# nowhere to go and the pool is dropped.
MIN_VIA_OUTSIDE_USD = 100.0


def cap_by_via_depth(pools: list[BuiltPool]) -> list[BuiltPool]:
    """Limit pools paired with an unchecked token (thin or not) by where that token can be sold.

    The second hop isn't modelled, so such a pool could look like it pays out its whole
    quote side. But that quote is a token whose own liquidity may sit mostly in this very
    pool (ai16z -> si16z: $1,359 total, zero volume; Jupiter ignores it). The pair token's
    liquidity outside this pool is treated as a virtual 50/50 second pool: the first pool
    is scaled down (same price, less depth) so its quote side is at most half of that,
    and dropped when there is almost nothing outside.
    """
    out = []
    for b in pools:
        if b.via in EXIT_MINTS or b.via_liquidity_usd is None:
            out.append(b)
            continue
        quote_usd = min(b.pool.quote_reserve, b.pool.quote_cap) * b.pool.quote_price_usd
        outside = b.via_liquidity_usd - quote_usd
        if outside < MIN_VIA_OUTSIDE_USD:
            continue
        k = min(1.0, outside / 2 / quote_usd) if quote_usd > 0 else 1.0
        if k < 1.0:
            b = replace(b, pool=scaled(b.pool, k))
        out.append(b)
    return out


MIN_REFERENCE_POOL_USD = 200.0  # a pool that can pay a seller less than this sets no price
MIN_REFERENCE_SHARE = 0.25  # share of all sellable liquidity the on-chain pools must hold


def onchain_price_usd(pools: list[BuiltPool], unvetted: bool = False) -> float | None:
    """Spot price across pools read on-chain, weighted by what each can pay a seller,
    or None if there are none."""
    # Weight = the quote side the pool really holds (x 2), not its total value: a
    # concentrated pool priced outside its range holds only the token, so its "spot"
    # is no trade anyone can make (13 Dec 2026, 2027: a Raydium CLMM with $555 of the
    # token and 0.05 SOL, spot +79%, moved the reference price +4% weighted by value).
    # Pools paired with another token carry that token's price too: vetted ones (PUMP,
    # JitoSOL...) set the reference only when no pool trades straight against
    # SOL/USDC/USDT (RBLX, 13 Dec 2026: a $14K two-hop pool 4.6% above moved it +0.65%).
    # An unvetted pair token's price is CoinGecko's snapshot, never fresh: such pools only
    # count when asked (`unvetted`, see services/liquidity).
    sellable = lambda b: 2 * min(b.pool.quote_reserve, b.pool.quote_cap) * b.pool.quote_price_usd
    onchain = [b for b in pools if b.onchain and b.spot_price_usd > 0 and (unvetted or b.via in EXIT_MINTS)
               and sellable(b) >= MIN_REFERENCE_POOL_USD]
    onchain = [b for b in onchain if not b.two_hop] or onchain
    # A few dollars read on-chain don't outvote the rest: when the pools we read hold under
    # a quarter of what the token's pools can pay, CoinGecko's price stays the reference
    # (LOOK, 13 Dec 2026: an emptied DLMM pool 2.3x above the market became the price,
    # and every real pool was then dropped as dead).
    everything = sum(sellable(b) for b in pools if b.pool.token_reserve > 0)
    if not onchain or sum(sellable(b) for b in onchain) < MIN_REFERENCE_SHARE * everything:
        return None
    live = [(b.spot_price_usd, sellable(b)) for b in onchain]
    total = sum(w for _, w in live)
    return sum(p * w for p, w in live) / total if total > 0 else None


def _recentre(pool: Pool, price_usd: float) -> Pool:
    """Same pool depth, spot price moved to `price_usd`."""
    price_in_quote = price_usd / pool.quote_price_usd
    if pool.bids:
        return reprice(pool, price_in_quote)
    if pool.concentrated and not pool.active_liquidity:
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
    """Drop dead pools and re-centre live snapshot ones on the market price.

    Falls back to the liquidity-weighted median pool price when CoinGecko has no
    market price for the token. A pool read on-chain against SOL/USDC/USDT or a vetted
    pair token (priced fresh) keeps its own price: that is the state a swap meets, gaps
    between pools included (OPCAT, 13 Dec 2026: moving the main PumpSwap/PUMP pool onto
    two small DLMM pools' price made every sell 3.7% too rich). Snapshots and pools paired
    with an unvetted token are re-centred, since their price carries a snapshot's lag.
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
        live = b.onchain and b.via in EXIT_MINTS
        out.append(replace(b, pool=b.pool if live else _recentre(b.pool, ref), price_drift=ratio - 1))
    return out


def with_second_hop_fee(pools: list[BuiltPool]) -> list[BuiltPool]:
    """Charge two-hop pools the second swap (pair token -> SOL/USDC) on top of their own fee."""
    return [
        replace(b, pool=replace(b.pool, fee=1 - (1 - b.pool.fee) * (1 - SECOND_HOP_FEE)),
                fee_source=f"{b.fee_source} + {SECOND_HOP_FEE * 100:g}% second swap")
        if b.two_hop else b
        for b in pools
    ]
