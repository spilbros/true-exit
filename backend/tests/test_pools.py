import math

import pytest

from app.core.exit_model import Pool
from app.core.pools import (
    SOL,
    USDC,
    USDT,
    BuiltPool,
    build_pools,
    exit_pool_addresses,
    exit_side,
    liquidity_weighted_median_price,
    pool_fee,
    pumpswap_fee,
    reconcile_prices,
)

MINT = "TokenMint1111111111111111111111111111111111"
PUMP = "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn"
MEME = "SomeOtherMeme111111111111111111111111111111"


def pool_json(base: str, quote: str, dex: str = "raydium", **attrs) -> dict:
    """Minimal pool object shaped like CoinGecko /pools/multi responses."""
    return {
        "attributes": {"address": attrs.pop("address", f"{base[:4]}-{quote[:4]}-{dex}"), "name": "X / Y", **attrs},
        "relationships": {
            "base_token": {"data": {"id": f"solana_{base}"}},
            "quote_token": {"data": {"id": f"solana_{quote}"}},
            "dex": {"data": {"id": dex}},
        },
    }


def built(token: float, quote: float, quote_usd: float = 1.0, concentrated: bool = False, addr: str = "p") -> BuiltPool:
    return BuiltPool(Pool(addr, "raydium", token, quote, quote_usd, 0.0025, concentrated), "dex default", USDC)


def test_exit_side_accepts_any_pair_token_on_either_side():
    assert exit_side(pool_json(MINT, SOL), MINT) == SOL
    assert exit_side(pool_json(USDC, MINT), MINT) == USDC
    assert exit_side(pool_json(MINT, PUMP), MINT) == PUMP
    assert exit_side(pool_json(MEME, MINT), MINT) == MEME  # routers sell through meme/meme pairs too
    assert exit_side(pool_json(MEME, SOL), MINT) is None  # pool without the token


def test_route_kind_follows_the_pair_token():
    def via(mint):
        return BuiltPool(Pool("p", "raydium", 1, 1, 1.0, 0.0025), "dex default", mint)
    assert not via(SOL).two_hop and not via(SOL).unknown_via
    assert via(PUMP).two_hop and not via(PUMP).unknown_via  # vetted intermediate
    assert via(MEME).two_hop and via(MEME).unknown_via


def test_exit_pool_addresses_filters_and_limits():
    listing = [pool_json(MINT, SOL, address="a"), pool_json(MEME, MINT, address="b"), pool_json(MINT, USDC, address="c")]
    listing.append(pool_json(MEME, SOL, address="d"))  # doesn't trade the token
    assert exit_pool_addresses(listing, MINT) == ["a", "b", "c"]
    assert exit_pool_addresses(listing, MINT, limit=1) == ["a"]


@pytest.mark.parametrize(
    ("attrs", "dex", "expected"),
    [
        ({"pool_fee_percentage": "0.3", "name": "A / B 1%"}, "orca", (0.003, "coingecko")),
        ({"pool_fee_percentage": None, "name": "A / B 1%"}, "orca", (0.01, "pool name")),
        ({"pool_fee_percentage": None, "name": "A / B"}, "orca", (0.003, "dex default")),
        ({"pool_fee_percentage": None, "name": "A / B"}, "unknown-dex", (0.003, "fallback")),
    ],
)
def test_pool_fee_precedence(attrs, dex, expected):
    fee, src = pool_fee(attrs, dex)
    assert fee == pytest.approx(expected[0]) and src == expected[1]


def test_build_pools_orients_token_side_and_classifies_dex():
    detail = [
        # token is quote here: balances and prices must be swapped
        pool_json(SOL, MINT, "raydium", base_token_balance="10", quote_token_balance="1000000",
                  base_token_price_usd="150", quote_token_price_usd="0.0015",
                  base_token_price_quote_token="100000", quote_token_price_base_token="0.00001"),
        pool_json(MINT, USDC, "orca", base_token_balance="5", quote_token_balance="5000",
                  base_token_price_usd="0.0015", quote_token_price_usd="1",
                  base_token_price_quote_token="0.0015", quote_token_price_base_token="666"),
        pool_json(MINT, SOL, "pump-fun", base_token_balance="1", quote_token_balance="1",
                  base_token_price_usd="1", quote_token_price_usd="1",
                  base_token_price_quote_token="1", quote_token_price_base_token="1"),
        pool_json(MINT, SOL, "raydium", base_token_balance=None, quote_token_balance=None),
    ]
    out = build_pools(detail, MINT)
    assert len(out) == 2  # bonding curve and pool without balances skipped
    cp, clmm = out
    assert cp.via == SOL and not cp.pool.concentrated
    assert cp.pool.token_reserve == pytest.approx(1_000_000) and cp.pool.quote_price_usd == 150
    assert cp.spot_price_usd == pytest.approx(0.0015)
    assert clmm.pool.concentrated and clmm.spot_price_usd == pytest.approx(0.0015)


def test_reconcile_drops_dead_pools_and_recentres_live_ones():
    live = built(1_000_000, 110_000, addr="live")  # 0.11, 10% above market
    dead = built(1_000, 100_000, concentrated=True, addr="dead")  # 100, 1000x above market
    out = reconcile_prices([live, dead], market_price_usd=0.10)
    assert [b.pool.address for b in out] == ["live"]
    r = out[0]
    assert r.spot_price_usd == pytest.approx(0.10)
    assert r.price_drift == pytest.approx(0.10)
    assert r.pool.token_reserve * r.pool.quote_reserve == pytest.approx(1_000_000 * 110_000)  # depth kept


def test_reconcile_recentres_concentrated_pool_keeping_value():
    p = built(500_000, 55_000, concentrated=True)
    (r,) = reconcile_prices([p], market_price_usd=0.10)
    assert r.spot_price_usd == pytest.approx(0.10)
    assert r.pool.quote_reserve * 2 == pytest.approx(110_000)


def test_reconcile_without_market_price_uses_liquidity_weighted_median():
    big = built(1_000_000, 100_000, addr="big")  # 0.10, most liquidity
    small = built(10_000, 1_200, addr="small")  # 0.12
    assert liquidity_weighted_median_price([big, small]) == pytest.approx(0.10)
    out = reconcile_prices([big, small], market_price_usd=None)
    assert all(math.isclose(b.spot_price_usd, 0.10, rel_tol=1e-9) for b in out)


def test_reconcile_with_no_usable_pools_returns_empty():
    assert reconcile_prices([built(0, 0)], market_price_usd=None) == []


PUMP_MINT = "NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump"


@pytest.mark.parametrize(
    "mint, quote, price_in_quote, expected",
    [
        (PUMP_MINT, SOL, 100 / 1e9, (0.0125, "pumpswap tier")),  # mcap 100 SOL: first tier
        (PUMP_MINT, SOL, 420 / 1e9, (0.012, "pumpswap tier")),  # bounds are exclusive at the top
        (PUMP_MINT, SOL, 5_000 / 1e9, (0.010, "pumpswap tier")),  # 4420-9820 SOL
        (PUMP_MINT, SOL, 200_000 / 1e9, (0.003, "pumpswap tier")),  # top tier
        (PUMP_MINT, USDC, 1_500_000 / 1e9, (0.010, "pumpswap tier")),  # 1M-2M USDC
        (PUMP_MINT, USDT, 1e-6, (0.003, "pumpswap flat")),  # no tier table for USDT
        ("Aqdp7kBfi9aUmB5Eiu5ZFtM7TVFMnaUjuYTet1hhKAtj", SOL, 1e-6, (0.003, "pumpswap flat")),
    ],
)
def test_pumpswap_fee(mint, quote, price_in_quote, expected):
    fee, src = pumpswap_fee(mint, quote, price_in_quote)
    assert (round(fee, 6), src) == expected


def test_liquid_pair_token_counts_as_vetted_intermediate():
    def via(liq):
        return BuiltPool(Pool("p", "raydium", 1, 1, 1.0, 0.0025), "dex default", MEME, via_liquidity_usd=liq)
    assert via(None).unknown_via  # not looked up: treated as thin
    assert via(50_000).unknown_via
    assert via(5_000_000).two_hop and not via(5_000_000).unknown_via


def test_build_pools_skips_pool_with_unpriced_pair_token():
    # Seen live: a meme/meme pool where CoinGecko has no price for the pair token.
    detail = [pool_json(MINT, MEME, "raydium", base_token_balance="100", quote_token_balance="100",
                        base_token_price_usd="1", quote_token_price_usd=None,
                        base_token_price_quote_token=None, quote_token_price_base_token=None)]
    assert build_pools(detail, MINT) == []


def test_two_hop_pools_pay_the_second_swap_and_direct_pools_do_not():
    from app.core.exit_model import Pool
    from app.core.pools import SECOND_HOP_FEE, SOL, BuiltPool, with_second_hop_fee

    pump = "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn"
    direct = BuiltPool(Pool("a", "pumpswap", 1e6, 1e3, 150.0, 0.003), "pumpswap flat", SOL)
    hop = BuiltPool(Pool("b", "pumpswap", 1e6, 1e5, 1.0, 0.003), "pumpswap flat", pump)
    d, h = with_second_hop_fee([direct, hop])
    assert d == direct
    assert h.pool.fee == pytest.approx(1 - 0.997 * (1 - SECOND_HOP_FEE))
    assert "second swap" in h.fee_source
