"""Stress scenario: the biggest pool is pulled."""

import pytest

from app.core.exit_model import anchored_pool
from app.core.pools import BuiltPool
from app.core.stress import biggest_pool_pulled

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
FEE = 0.0025


def built(address: str, tokens: float, quote: float, locked: float | None = None) -> BuiltPool:
    pool = anchored_pool(address, "raydium", tokens, quote, quote / tokens, 1.0, FEE, concentrated=False)
    return BuiltPool(pool, "pool account", USDC, locked_pct=locked)


def cp_out(x: float, y: float, a: float) -> float:
    a_in = a * (1 - FEE)
    return y * a_in / (x + a_in)


def test_no_pools_or_nothing_to_sell():
    assert biggest_pool_pulled([], 100.0) is None
    assert biggest_pool_pulled([built("a", 1e6, 1e5)], 0.0) is None


def test_single_pool_means_no_way_out():
    r = biggest_pool_pulled([built("a", 1_000_000, 100_000, locked=100.0)], 10_000)
    assert r.only_pool and r.receive_without_usd == 0.0 and r.drop_pct == 100.0
    assert r.locked_pct == 100.0 and r.share_of_liquidity == 1.0
    assert r.receive_usd == pytest.approx(cp_out(1_000_000, 100_000, 10_000), rel=1e-6)


def test_biggest_pool_removed_leaves_the_exact_constant_product_sell_on_the_rest():
    big, small = built("big", 3_000_000, 300_000), built("small", 1_000_000, 100_000)
    a = 50_000
    r = biggest_pool_pulled([small, big], a)
    assert r.pool_address == "big" and not r.only_pool and r.locked_pct is None
    assert r.share_of_liquidity == pytest.approx(0.75)
    assert r.receive_without_usd == pytest.approx(cp_out(1_000_000, 100_000, a), rel=1e-6)
    # Same price in both pools, so the optimal split is proportional to depth.
    assert r.receive_usd == pytest.approx(cp_out(4_000_000, 400_000, a), rel=1e-4)
    assert r.drop_pct == pytest.approx((1 - r.receive_without_usd / r.receive_usd) * 100)
    assert 0 < r.drop_pct < 100


def test_pieces_without_refill_add_up_to_one_big_sell():
    """Exit plan's 'no refill' case: on a constant-product pool, n pieces sold back to back
    into the reserves the last one left get what one sell of the total gets (fee kept out
    of the pool), so splitting saves nothing unless traders refill the pool in between."""
    from app.core.exit_model import pool_output_usd

    x, y, piece, n = 1_000_000.0, 100_000.0, 20_000.0, 10
    total_at_once = pool_output_usd(built("p", x, y).pool, piece * n)
    got = 0.0
    for _ in range(n):
        out = cp_out(x, y, piece)
        got += out
        x, y = x + piece * (1 - FEE), y - out
    assert got == pytest.approx(total_at_once, rel=1e-9)
