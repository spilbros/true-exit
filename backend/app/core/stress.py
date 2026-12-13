"""Stress scenario: the biggest pool is pulled. What would the same sell get from what's left?

A scenario, not a forecast: it says how much of an exit leans on one liquidity provider.
Uses the pool model only (no Jupiter adjustment), on both sides of the comparison.
"""

from __future__ import annotations

from app.core.exit_model import optimal_split
from app.core.pools import BuiltPool
from app.schemas import LiquidityPull


def biggest_pool_pulled(built: list[BuiltPool], amount: float) -> LiquidityPull | None:
    """Sell `amount` tokens with and without the pool holding the most liquidity.
    None when there are no pools or nothing to sell."""
    usable = [b for b in built if b.pool.token_reserve > 0 and b.pool.quote_reserve > 0]
    if not usable or amount <= 0:
        return None
    biggest = max(usable, key=lambda b: b.pool.liquidity_usd)
    rest = [b.pool for b in usable if b is not biggest]
    receive = optimal_split([b.pool for b in usable], amount).output_usd
    without = optimal_split(rest, amount).output_usd if rest else 0.0
    return LiquidityPull(
        pool_address=biggest.pool.address,
        dex=biggest.pool.dex,
        liquidity_usd=biggest.pool.liquidity_usd,
        share_of_liquidity=biggest.pool.liquidity_usd / (sum(b.pool.liquidity_usd for b in usable) or 1.0),
        locked_pct=biggest.locked_pct,
        only_pool=not rest,
        receive_usd=receive,
        receive_without_usd=without,
        drop_pct=(1 - without / receive) * 100 if receive > 0 else 0.0,
    )
