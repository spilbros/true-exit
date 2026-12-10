import math

import pytest

from app.core.exit_model import Pool, anchored_pool, loss_pct, optimal_split, pool_output_usd


def cp(token: float, quote: float, fee: float = 0.0025, quote_usd: float = 1.0, addr: str = "p") -> Pool:
    return Pool(addr, "raydium", token, quote, quote_usd, fee)


def test_constant_product_output_matches_formula():
    pool = cp(1_000_000, 100_000, fee=0.003)
    q = 10_000
    expected = 100_000 * q * 0.997 / (1_000_000 + q * 0.997)
    assert pool_output_usd(pool, q) == pytest.approx(expected)


def test_output_converts_quote_to_usd():
    pool = cp(1_000, 10, fee=0.0, quote_usd=150.0)
    assert pool_output_usd(pool, 1) == pytest.approx(10 * 1 / 1_001 * 150)


def test_zero_or_negative_amount_gives_zero():
    pool = cp(1_000, 1_000)
    assert pool_output_usd(pool, 0) == 0
    assert optimal_split([pool], 0).output_usd == 0
    assert optimal_split([], 100).output_usd == 0


def test_split_across_two_identical_pools_equals_one_double_pool():
    a, b = cp(1_000_000, 50_000, addr="a"), cp(1_000_000, 50_000, addr="b")
    double = cp(2_000_000, 100_000)
    split = optimal_split([a, b], 100_000)
    assert split.amounts[0] == pytest.approx(split.amounts[1])
    assert split.output_usd == pytest.approx(pool_output_usd(double, 100_000), rel=1e-9)


def test_split_routes_full_amount_and_beats_any_single_pool():
    pools = [cp(1_000_000, 80_000, addr="a"), cp(300_000, 20_000, fee=0.01, addr="b"), cp(50_000, 4_000, addr="c")]
    amount = 200_000
    split = optimal_split(pools, amount)
    assert sum(split.amounts) == pytest.approx(amount)
    assert all(a >= 0 for a in split.amounts)
    for p in pools:
        assert split.output_usd >= pool_output_usd(p, amount)


def test_small_sell_goes_only_to_best_priced_pool():
    better = cp(1_000_000, 110_000, addr="better")  # 0.11 per token
    worse = cp(1_000_000, 100_000, addr="worse")  # 0.10 per token
    split = optimal_split([better, worse], 10)
    assert split.amounts[1] == 0
    assert split.amounts[0] == pytest.approx(10)


def test_split_equalises_marginal_price_across_used_pools():
    pools = [cp(1_000_000, 100_000, addr="a"), cp(400_000, 41_000, fee=0.003, addr="b")]
    split = optimal_split(pools, 300_000)

    def marginal(p: Pool, q: float) -> float:
        g = 1 - p.fee
        return p.quote_price_usd * p.quote_reserve * p.token_reserve * g / (p.token_reserve + q * g) ** 2

    m = [marginal(p, q) for p, q in zip(pools, split.amounts)]
    assert m[0] == pytest.approx(m[1], rel=1e-6)


def test_anchored_constant_product_with_consistent_balances_is_unchanged():
    pool = anchored_pool("p", "raydium", 1_000_000, 100_000, 0.1, 1.0, 0.0025, concentrated=False)
    assert pool.token_reserve == pytest.approx(1_000_000)
    assert pool.quote_reserve == pytest.approx(100_000)


def test_anchored_constant_product_recentres_on_reported_price_keeping_depth():
    # Balances imply 0.11, reported price is 0.10.
    pool = anchored_pool("p", "pumpswap", 1_000_000, 110_000, 0.10, 1.0, 0.0025, concentrated=False)
    assert pool.quote_reserve / pool.token_reserve == pytest.approx(0.10)
    assert pool.token_reserve * pool.quote_reserve == pytest.approx(1_000_000 * 110_000)


def test_anchored_concentrated_pool_ignores_balance_ratio():
    # Out-of-range CLMM pool: almost all quote, balance ratio is 30x the real price.
    pool = anchored_pool("p", "meteora-dlmm-pro", 1_000, 3_000, 0.1, 1.0, 0.003, concentrated=True)
    assert pool.quote_reserve / pool.token_reserve == pytest.approx(0.1)
    assert pool.quote_reserve * 2 == pytest.approx(1_000 * 0.1 + 3_000)  # same total value
    # A tiny sell must not get a better-than-market price.
    assert pool_output_usd(pool, 1) < 0.1


def test_anchored_concentrated_pool_never_pays_more_quote_than_it_holds():
    # Mostly-token CLMM pool: $2,825 of token, $1,033 of quote (seen on ai16z / SOL).
    pool = anchored_pool("p", "orca", 28_250, 1_033, 0.1, 1.0, 0.003, concentrated=True)
    assert pool.quote_reserve == pytest.approx(1_033)
    assert pool.quote_reserve / pool.token_reserve == pytest.approx(0.1)  # still at the market price
    assert pool_output_usd(pool, 1e12) < 1_033


def test_anchored_pool_with_empty_side_is_unusable():
    pool = anchored_pool("p", "raydium", 0, 1_000, 0.1, 1.0, 0.0025, concentrated=False)
    assert optimal_split([pool], 100).output_usd == 0


def test_loss_pct():
    assert loss_pct(1_000, 0.1, 95) == pytest.approx(5.0)
    assert loss_pct(0, 0.1, 0) == 0
    assert math.isclose(loss_pct(10, 1.0, 10), 0.0, abs_tol=1e-12)


def test_max_amount_within_loss_hits_the_budget():
    from app.core.exit_model import max_amount_within_loss

    pools = [cp(1_000_000, 100_000), cp(500_000, 50_000, fee=0.01)]
    price = 0.1
    amount = max_amount_within_loss(pools, price, 3.0)
    assert loss_pct(amount, price, optimal_split(pools, amount).output_usd) == pytest.approx(3.0, abs=1e-6)


def test_max_amount_within_loss_is_zero_when_fees_exceed_budget():
    from app.core.exit_model import max_amount_within_loss

    assert max_amount_within_loss([cp(1_000_000, 100_000, fee=0.02)], 0.1, 1.0) == 0.0
    assert max_amount_within_loss([], 0.1, 5.0) == 0.0
