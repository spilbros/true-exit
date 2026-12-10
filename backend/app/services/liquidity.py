"""Load a token's exit liquidity from CoinGecko."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.clients.coingecko import CoinGeckoClient
from app.core.pools import BuiltPool, build_pools, exit_pool_addresses, exit_side, reconcile_prices


@dataclass(frozen=True)
class TokenLiquidity:
    pools: list[BuiltPool] = field(default_factory=list)
    volume_24h_usd: float | None = None  # across the token's exit pools, from the pool listing


async def load_token_liquidity(cg: CoinGeckoClient, mint: str, market_price_usd: float | None) -> TokenLiquidity:
    """Pools the token can be sold into, reconciled with the market price (2 calls).

    `market_price_usd` is the token's price from CoinGecko (token or wallet-balance
    endpoint), or None if CoinGecko has none. Dead pools are dropped, live ones are
    re-centred on it.
    """
    listing = await cg.token_pools(mint)
    volume = sum(
        float((p["attributes"].get("volume_usd") or {}).get("h24") or 0) for p in listing if exit_side(p, mint)
    )
    addresses = exit_pool_addresses(listing, mint)
    if not addresses:
        return TokenLiquidity([], volume)
    built = build_pools(await cg.pools_multi(addresses), mint)
    return TokenLiquidity(reconcile_prices(built, market_price_usd), volume)


async def load_exit_pools(cg: CoinGeckoClient, mint: str, market_price_usd: float | None) -> list[BuiltPool]:
    return (await load_token_liquidity(cg, mint, market_price_usd)).pools
