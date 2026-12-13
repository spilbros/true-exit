"""Load a token's exit liquidity from CoinGecko."""

from __future__ import annotations

import asyncio

from dataclasses import dataclass, field, replace

from app.clients.coingecko import CoinGeckoClient
from app.clients.solana_rpc import SolanaRPC, TransferFee
from app.core.pools import (
    EXIT_MINTS,
    SOL,
    USDC,
    USDT,
    BuiltPool,
    build_pools,
    cap_by_via_depth,
    exit_pool_addresses,
    exit_side,
    onchain_price_usd,
    reconcile_prices,
    with_onchain_reserves,
    with_second_hop_fee,
    with_quote_prices,
)


@dataclass(frozen=True)
class TokenLiquidity:
    pools: list[BuiltPool] = field(default_factory=list)
    volume_24h_usd: float | None = None  # across the token's exit pools, from the pool listing
    transfer_fee: TransferFee | None = None  # Token-2022 transfer fee; None if not checked
    price_source: str = "coingecko"  # "onchain": the reference price comes from live pool reserves


def with_transfer_fee(pools: list[BuiltPool], fee: TransferFee | None) -> list[BuiltPool]:
    """Charge the token's transfer fee on top of each pool's swap fee.

    The pool receives amount x (1 - transfer fee) and then takes its own fee, so the
    two compound: 1 - (1 - swap)(1 - transfer).
    """
    if not fee or fee.bps <= 0:
        return pools
    return [
        replace(b, pool=replace(b.pool, fee=1 - (1 - b.pool.fee) * (1 - fee.rate)),
                fee_source=f"{b.fee_source} + {fee.bps / 100:g}% transfer fee")
        for b in pools
    ]


UNVETTED_PRICE_GAP = 0.10


# CoinGecko's pool list for a stablecoin is flooded with fake concentrated pools pairing
# it with unknown tokens at "billions" of reserves (13 Dec 2026: the first 20 USDC pools,
# real SOL/USDC only on page 2). For these, the real pools come from their partners' lists.
STABLE_PARTNERS = {USDC: (SOL, USDT), USDT: (SOL, USDC)}


async def pool_listing(cg: CoinGeckoClient, mint: str) -> list[dict]:
    """The token's pools; for USDC/USDT, its pairs with vetted tokens taken from those
    tokens' own (clean) pool lists, plus any vetted pairs in its own list."""
    partners = STABLE_PARTNERS.get(mint)
    if not partners:
        return await cg.token_pools(mint)
    lists = await asyncio.gather(cg.token_pools(mint), *(cg.token_pools(p) for p in partners))
    seen: set[str] = set()
    out = []
    for p in (p for lst in lists for p in lst):
        addr = p["attributes"]["address"]
        if addr not in seen and exit_side(p, mint) in EXIT_MINTS:
            seen.add(addr)
            out.append(p)
    return out


async def load_token_liquidity(
    cg: CoinGeckoClient, mint: str, market_price_usd: float | None, rpc: SolanaRPC | None = None
) -> TokenLiquidity:
    """Pools the token can be sold into, reconciled with the market price (2 calls).

    `market_price_usd` is the token's price from CoinGecko (token or wallet-balance
    endpoint), or None if CoinGecko has none. Dead pools are dropped, live ones are
    re-centred on it. With `rpc`, the token's on-chain transfer fee is charged too.
    """
    listing, fee = await asyncio.gather(pool_listing(cg, mint), rpc.transfer_fee(mint) if rpc else _none())
    volume = sum(
        float((p["attributes"].get("volume_usd") or {}).get("h24") or 0) for p in listing if exit_side(p, mint)
    )
    addresses = exit_pool_addresses(listing, mint)
    if not addresses:
        return TokenLiquidity([], volume, fee)
    built = build_pools(await cg.pools_multi(addresses), mint)
    built = with_quote_prices(built, await _pair_prices(cg, {b.via for b in built}))
    if rpc:
        built = with_onchain_reserves(built, await rpc.pool_reserves([b.pool.address for b in built]), mint)
    live_price = onchain_price_usd(built)
    if live_price is None and (paired := onchain_price_usd(built, unvetted=True)):
        # Only pools paired with an unvetted token were read: their price carries that
        # token's CoinGecko snapshot (SC, 13 Dec 2026: +3.9% off), so CoinGecko's own price
        # wins unless it is more than 10% away, when it is the stale one (ASTRA: -17%).
        if not market_price_usd or abs(paired / market_price_usd - 1) > UNVETTED_PRICE_GAP:
            live_price = paired
    # Live constant-product pools are where the price is actually made; CoinGecko's
    # price can trail them by a few percent, which the exit would inherit.
    built = reconcile_prices(built, live_price or market_price_usd)
    built = cap_by_via_depth(await with_via_liquidity(cg, built))
    built = with_second_hop_fee(built)
    return TokenLiquidity(with_transfer_fee(built, fee), volume, fee, "onchain" if live_price else "coingecko")


async def with_via_liquidity(cg: CoinGeckoClient, pools: list[BuiltPool]) -> list[BuiltPool]:
    """Look up the own liquidity of every pair token outside the vetted list (one
    /tokens/multi call per 30). A token CoinGecko doesn't return stays unchecked."""
    vias = sorted({b.via for b in pools if b.via not in EXIT_MINTS})
    if not vias:
        return pools
    try:
        liq = await cg.tokens_liquidity(vias)
    except Exception:  # noqa: BLE001 - the lookup only narrows the model; keep going without it
        return pools
    return [replace(b, via_liquidity_usd=liq[b.via]) if b.via in liq else b for b in pools]


async def _pair_prices(cg: CoinGeckoClient, vias: set[str]) -> dict[str, float]:
    """Fresh prices of the vetted pair tokens, in USDC: Jupiter pays out USDC, so that is
    the dollar every figure here is in. One cached call shared by a whole wallet."""
    if not vias & EXIT_MINTS:
        return {}
    try:
        usd = await cg.token_prices(sorted(EXIT_MINTS))  # same key for every token: cache hits
    except Exception:  # noqa: BLE001 - a missing price only means keeping the snapshot's
        return {}
    usdc = usd.get(USDC)
    if not usdc:
        return {}
    return {m: p / usdc for m, p in usd.items()}


async def _none() -> None:
    return None


async def load_exit_pools(cg: CoinGeckoClient, mint: str, market_price_usd: float | None) -> list[BuiltPool]:
    return (await load_token_liquidity(cg, mint, market_price_usd)).pools
