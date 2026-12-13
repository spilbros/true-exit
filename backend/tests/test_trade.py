import pytest

from app.core.exit_model import Pool, buy_side, optimal_split
from app.core.pools import USDC, BuiltPool
from app.core import trade
from app.core.trade import analyse_trade


def bp(token, quote, quote_usd=1.0, fee=0.0025, concentrated=False, addr="p"):
    return BuiltPool(Pool(addr, "raydium", token, quote, quote_usd, fee, concentrated), "dex default", USDC)


def test_buy_side_matches_constant_product_buy_formula():
    # 1M tokens vs 1,000 SOL at $100: token price $0.10.
    pool = Pool("p", "raydium", 1_000_000, 1_000, 100.0, 0.003)
    usd = 5_000
    sol_in = usd / 100
    tokens = 1_000_000 * sol_in * 0.997 / (1_000 + sol_in * 0.997)
    out = optimal_split([buy_side(pool, 0.1)], usd).output_usd
    assert out == pytest.approx(tokens * 0.1)


def test_round_trip_costs_more_than_either_leg_and_grows_with_size():
    pools = [bp(1_000_000, 100_000), bp(500_000, 50_000, concentrated=True, addr="c")]
    small = analyse_trade(pools, 100, has_market_price=True, volume_24h_usd=1e5)
    big = analyse_trade(pools, 20_000, has_market_price=True, volume_24h_usd=1e5)
    assert small and big
    for t in (small, big):
        assert t.round_trip_pct > t.entry_loss_pct > 0
        assert t.round_trip_pct > t.exit_loss_pct > 0
        assert t.sell_back_low_usd <= t.sell_back_usd <= t.sell_back_high_usd <= t.usd
    assert big.round_trip_pct > small.round_trip_pct
    # Two 0.25% fees plus ~0.067% price impact per leg ($100 spread over $150k of quote).
    assert small.round_trip_pct == pytest.approx(0.5 + 2 * 0.1 * 0.67, abs=0.05)


def test_max_sizes_are_ordered_and_respect_budgets():
    pools = [bp(1_000_000, 100_000)]
    t = analyse_trade(pools, 1_000, has_market_price=True, volume_24h_usd=1e5)
    assert t
    assert [m.sell_usd for m in t.max_buy] == sorted(m.sell_usd for m in t.max_buy)
    # Buying $x into a symmetric CP pool costs the same as selling $x worth: limits match.
    for b, p in zip(t.max_buy, t.max_position):
        assert b.sell_usd == pytest.approx(p.sell_usd, rel=0.05)


def test_curve_is_monotonic_and_no_pools_gives_none():
    t = analyse_trade([bp(1_000_000, 100_000)], 500, has_market_price=True, volume_24h_usd=1e5)
    assert t
    rts = [p.round_trip_pct for p in t.curve]
    assert rts == sorted(rts)
    assert analyse_trade([], 500, has_market_price=True, volume_24h_usd=None) is None


def test_max_safe_buy_is_the_size_where_the_round_trip_hits_the_budget():
    pools = [bp(1_000_000, 100_000)]
    t = analyse_trade(pools, 1_000, has_market_price=True, volume_24h_usd=1e5)
    assert t
    sizes = {m.max_loss_pct: m.sell_usd for m in t.max_safe}
    assert sizes[1] < sizes[3] < sizes[5]
    for budget, size in sizes.items():
        at = analyse_trade(pools, size, has_market_price=True, volume_24h_usd=1e5)
        assert at.round_trip_pct == pytest.approx(budget, abs=0.01)
    # Round trip spends a budget on both legs, so it allows less than the exit-only limit.
    assert sizes[3] < next(m.sell_usd for m in t.max_position if m.max_loss_pct == 3)


def test_max_safe_buy_is_zero_when_fees_alone_exceed_the_budget():
    t = analyse_trade([bp(1_000_000, 100_000, fee=0.01)], 100, has_market_price=True, volume_24h_usd=1e5)
    assert t and t.max_safe[0].max_loss_pct == 1 and t.max_safe[0].sell_usd == 0.0


def test_round_trip_range_never_tops_out_at_zero_cost():
    pools = [bp(1_000_000_000, 100_000_000, fee=0.0005), bp(500_000, 50_000, fee=0.01, concentrated=True, addr="c")]
    t = analyse_trade(pools, 5_000, has_market_price=True, volume_24h_usd=1e7)
    assert t.sell_back_high_usd <= 5_000 * (1 - 0.0005) ** 2
    assert t.sell_back_usd <= t.sell_back_high_usd


def test_round_trip_range_drops_the_price_error_on_both_sides():
    # Deep classic pool: the round trip's only uncertainty is depth, so the range hugs the estimate
    # (no wider than the minimum half-width) instead of reaching up to "no cost at all".
    t = analyse_trade([bp(1_000_000_000, 100_000_000)], 5_000, has_market_price=True, volume_24h_usd=1e7)
    assert t
    floor = trade.ROUND_TRIP_MIN_HALF_WIDTH * t.usd
    assert t.sell_back_high_usd - t.sell_back_usd <= floor + 1e-6
    assert t.sell_back_usd - t.sell_back_low_usd == pytest.approx(floor)


def test_round_trip_range_never_collapses_to_a_point():
    # Jupiter's extra hops and rounding land a few hundredths of a percent off even here.
    t = analyse_trade([bp(1_000_000_000, 1_000_000_000)], 500, has_market_price=True, volume_24h_usd=1e7)
    assert t and t.sell_back_low_usd <= t.sell_back_usd - 0.0025 * 500 + 1e-9


def test_round_trip_low_never_goes_negative():
    t = analyse_trade([bp(1_000_000, 1_000)], 50_000, has_market_price=True, volume_24h_usd=1e3)
    assert t and t.sell_back_low_usd >= 0
