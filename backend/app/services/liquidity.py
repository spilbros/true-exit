"""Load a token's exit liquidity from CoinGecko."""

from __future__ import annotations

from app.clients.coingecko import CoinGeckoClient
from app.core.pools import BuiltPool, build_pools, reconcile_prices, exit_pool_addresses


async def load_exit_pools(cg: CoinGeckoClient, mint: str, market_price_usd: float | None) -> list[BuiltPool]:
    """Pools the token can be sold into, reconciled with the market price (2 calls).

    `market_price_usd` is the token's price from CoinGecko (token or wallet-balance
    endpoint), or None if CoinGecko has none. Dead pools are dropped, live ones are
    re-centred on it.
    """
    listing = await cg.token_pools(mint)
    addresses = exit_pool_addresses(listing, mint)
    if not addresses:
        return []
    built = build_pools(await cg.pools_multi(addresses), mint)
    return reconcile_prices(built, market_price_usd)
