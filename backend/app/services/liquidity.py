"""Load a token's exit liquidity from CoinGecko."""

from __future__ import annotations

import asyncio

from dataclasses import dataclass, field, replace

from app.clients.coingecko import CoinGeckoClient
from app.clients.solana_rpc import SolanaRPC, TransferFee
from app.core.pools import (
    EXIT_MINTS,
    USDC,
    VIA_LOOKUPS,
    BuiltPool,
    CONSTANT_PRODUCT_DEXES,
    build_pools,
    cap_by_via_depth,
    exit_pool_addresses,
    exit_side,
    onchain_price_usd,
    reconcile_prices,
    with_onchain_reserves,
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


async def load_token_liquidity(
    cg: CoinGeckoClient, mint: str, market_price_usd: float | None, rpc: SolanaRPC | None = None
) -> TokenLiquidity:
    """Pools the token can be sold into, reconciled with the market price (2 calls).

    `market_price_usd` is the token's price from CoinGecko (token or wallet-balance
    endpoint), or None if CoinGecko has none. Dead pools are dropped, live ones are
    re-centred on it. With `rpc`, the token's on-chain transfer fee is charged too.
    """
    listing, fee = await asyncio.gather(cg.token_pools(mint), rpc.transfer_fee(mint) if rpc else _none())
    volume = sum(
        float((p["attributes"].get("volume_usd") or {}).get("h24") or 0) for p in listing if exit_side(p, mint)
    )
    addresses = exit_pool_addresses(listing, mint)
    if not addresses:
        return TokenLiquidity([], volume, fee)
    built = build_pools(await cg.pools_multi(addresses), mint)
    built = with_quote_prices(built, await _pair_prices(cg, {b.via for b in built}))
    if rpc:
        cp = [b.pool.address for b in built if b.pool.dex in CONSTANT_PRODUCT_DEXES]
        built = with_onchain_reserves(built, await rpc.pool_reserves(cp), mint)
    live_price = onchain_price_usd(built)
    # Live constant-product pools are where the price is actually made; CoinGecko's
    # price can trail them by a few percent, which the exit would inherit.
    built = reconcile_prices(built, live_price or market_price_usd)
    built = cap_by_via_depth(await with_via_liquidity(cg, built))
    return TokenLiquidity(with_transfer_fee(built, fee), volume, fee, "onchain" if live_price else "coingecko")


async def with_via_liquidity(cg: CoinGeckoClient, pools: list[BuiltPool]) -> list[BuiltPool]:
    """Look up the own liquidity of pair tokens outside the vetted list (largest pools
    first, VIA_LOOKUPS tokens at most); the rest stay unchecked, i.e. treated as thin."""
    vias: list[str] = []
    for b in sorted(pools, key=lambda b: b.pool.liquidity_usd, reverse=True):
        if b.via not in EXIT_MINTS and b.via not in vias:
            vias.append(b.via)
    vias = vias[:VIA_LOOKUPS]
    if not vias:
        return pools
    found = await asyncio.gather(*(cg.token(v) for v in vias), return_exceptions=True)
    liq = {
        v: float(t.get("total_reserve_in_usd") or 0)
        for v, t in zip(vias, found) if not isinstance(t, BaseException)
    }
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
