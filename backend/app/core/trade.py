"""Pre-trade check: what entering a position of $X costs, and what getting out of
it would cost at today's liquidity. Pure functions, no I/O.

Both legs are priced against the pools as they are now. The round trip is "buy
now, sell later at the same market price": it is the cost the trader carries
from liquidity alone, before the price moves either way. (Selling back into the
pool your own buy just moved would only cost fees, which says nothing about the
exit you will face later.)
"""

from __future__ import annotations

import math
from dataclasses import replace

from app.core import confidence
from app.core.exit_model import buy_side, loss_pct, max_amount_within_loss, optimal_split
from app.core.pools import BuiltPool
from app.core.position import LOSS_BUDGETS_PCT, CURVE_MIN_USD
from app.schemas import MaxSell, RoundTripPoint, TradeCheck

CURVE_POINTS = 16
ROUND_TRIP_MIN_HALF_WIDTH = 0.0025  # 0.25% of the trade: see TradeCheck range below (calibrated on the 13 Dec round-trip run)


def _round_trip(sell_pools: list, buy_pools: list, price: float, usd: float) -> tuple[float, float, float, object, object]:
    """(tokens bought, token value at market, USD from selling them back, buy split, sell split)."""
    buy = optimal_split(buy_pools, usd)
    tokens = buy.output_usd / price
    sell = optimal_split(sell_pools, tokens)
    return tokens, buy.output_usd, sell.output_usd, buy, sell


def max_safe_buy(sell_pools: list, buy_pools: list, price: float, budget_pct: float) -> float:
    """Largest USD buy whose round trip (in now, out later at today's price and
    liquidity) loses at most `budget_pct` percent. 0 when even a tiny one costs more,
    e.g. two 1% pool fees against a 1% budget.

    The round-trip loss grows with size (both legs move further along their curves),
    so we bisect on the USD amount.
    """
    def rt(usd: float) -> float:
        return loss_pct(usd, 1.0, _round_trip(sell_pools, buy_pools, price, usd)[2])

    depth = sum(p.quote_reserve * p.quote_price_usd for p in sell_pools)
    if depth <= 0 or rt(min(1.0, depth * 1e-6)) > budget_pct:
        return 0.0
    lo, hi = 0.0, depth * 100
    for _ in range(50):
        mid = (lo + hi) / 2
        if rt(mid) <= budget_pct:
            lo = mid
        else:
            hi = mid
    return lo


def curve_sizes_usd(usd: float, points: int = CURVE_POINTS) -> list[float]:
    top = max(usd * 5, 1_000.0)
    step = (math.log(top) - math.log(CURVE_MIN_USD)) / (points - 1)
    return [math.exp(math.log(CURVE_MIN_USD) + i * step) for i in range(points)]


def analyse_trade(
    built: list[BuiltPool],
    usd: float,
    *,
    has_market_price: bool,
    volume_24h_usd: float | None,
) -> TradeCheck | None:
    """Entry, exit and round-trip cost of buying `usd` worth of the token, or None without pools."""
    if not built or usd <= 0:
        return None
    price = built[0].spot_price_usd  # reconciled pools all sit at the market price
    if price <= 0:
        return None
    sell_pools = [b.pool for b in built]
    buy_built = [replace(b, pool=buy_side(b.pool, price)) for b in built]
    buy_pools = [b.pool for b in buy_built]

    tokens, value, back, buy, sell = _round_trip(sell_pools, buy_pools, price, usd)
    kw = dict(has_market_price=has_market_price, volume_24h_usd=volume_24h_usd)
    entry_a = confidence.assess(buy_built, buy.amounts, buy.output_usd, usd, **kw)
    exit_a = confidence.assess(built, sell.amounts, back, value, **kw)
    # The weaker of the two legs sets the confidence of the whole check.
    order = {"high": 0, "medium": 1, "low": 2}
    weaker = max(entry_a, exit_a, key=lambda a: order[a.confidence])

    curve = []
    for size in curve_sizes_usd(usd):
        _, v, b, _, _ = _round_trip(sell_pools, buy_pools, price, size)
        curve.append(RoundTripPoint(
            usd=size,
            entry_loss_pct=loss_pct(size, 1.0, v),
            exit_loss_pct=loss_pct(v / price, price, b),
            round_trip_pct=loss_pct(size, 1.0, b),
        ))

    max_buy = [
        MaxSell(max_loss_pct=p, sell_usd=max_amount_within_loss(buy_pools, 1.0, p), share_of_position=None)
        for p in LOSS_BUDGETS_PCT
    ]
    max_position = [
        MaxSell(max_loss_pct=p, sell_usd=max_amount_within_loss(sell_pools, price, p) * price, share_of_position=None)
        for p in LOSS_BUDGETS_PCT
    ]
    max_safe = [
        MaxSell(max_loss_pct=p, sell_usd=max_safe_buy(sell_pools, buy_pools, price, p), share_of_position=None)
        for p in LOSS_BUDGETS_PCT
    ]
    # Buying and selling straight back at the same price: the price error cancels, and
    # no route among these pools pays both legs' fees at less than the cheapest one.
    cheapest_fee = min((p.fee for p in sell_pools if p.token_reserve > 0), default=0.0)
    ceiling = usd * (1 - cheapest_fee) ** 2
    # With the price error cancelled, a small or deep round trip's range collapses to a
    # point; Jupiter's routes (extra USDC/SOL hops, rounding) still land a few hundredths
    # of a percent off. Never narrower than this share of the trade on either side.
    floor = usd * ROUND_TRIP_MIN_HALF_WIDTH
    return TradeCheck(
        usd=usd,
        tokens=tokens,
        value_usd=value,
        entry_loss_pct=loss_pct(usd, 1.0, value),
        sell_back_usd=back,
        # Range of the round trip: both legs' depth errors compound, but their price error
        # cancels (the buy and the sell-back meet the same reference price).
        sell_back_low_usd=max(0.0, min(back * (entry_a.low_usd / buy.output_usd - entry_a.price_lo)
                              * (exit_a.low_usd / back - exit_a.price_lo), back - floor)) if back and buy.output_usd else 0.0,
        sell_back_high_usd=max(min(
            max(back * (entry_a.high_usd / buy.output_usd - entry_a.price_hi) * (exit_a.high_usd / back - exit_a.price_hi),
                back + floor),
            ceiling,
        ), back) if back and buy.output_usd else 0.0,
        exit_loss_pct=loss_pct(tokens, price, back),
        round_trip_pct=loss_pct(usd, 1.0, back),
        confidence=weaker.confidence,
        confidence_reasons=sorted(set(entry_a.reasons) | set(exit_a.reasons)),
        max_buy=max_buy,
        max_position=max_position,
        max_safe=max_safe,
        curve=curve,
    )
