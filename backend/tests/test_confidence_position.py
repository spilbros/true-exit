import pytest

from app.core import confidence
from app.core.exit_model import Pool, optimal_split
from app.core.pools import USDC, BuiltPool
from app.core.position import analyse_position, curve_sizes_usd

PUMP = "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn"


def bp(token, quote, concentrated=False, via=USDC, addr="p"):
    return BuiltPool(Pool(addr, "raydium", token, quote, 1.0, 0.0025, concentrated), "dex default", via)


def run(pools, amount, **kw):
    split = optimal_split([b.pool for b in pools], amount)
    args = dict(has_market_price=True, volume_24h_usd=10_000.0)
    args.update(kw)
    return split, confidence.assess(pools, split.amounts, split.output_usd, amount * 0.1, **args)


def test_constant_product_route_is_high_confidence_with_tight_range():
    split, a = run([bp(1_000_000, 100_000)], 10_000)  # $1k into $200k of liquidity
    ratio = 1_000 / 200_000
    lo, hi = confidence.BAND_PRICE
    assert a.confidence == "high"
    assert a.low_usd == pytest.approx(split.output_usd * (1 + lo - confidence.CP_DEPTH_SLOPE[0] * ratio))
    assert a.high_usd == pytest.approx(split.output_usd * (1 + hi + confidence.CP_DEPTH_SLOPE[1] * ratio))


def test_concentrated_or_two_hop_route_lowers_confidence_and_widens_range():
    split, a = run([bp(1_000_000, 100_000, concentrated=True)], 100_000)  # ~9% loss
    assert a.confidence == "medium" and a.approx_share == pytest.approx(1.0)
    ratio = 10_000 / 200_000
    hi = confidence.BAND_PRICE[1] + confidence.CONCENTRATED_DEPTH_SLOPE * ratio
    cap = 10_000 * (1 + confidence.BAND_PRICE[1])  # never above paper value plus the price band
    assert a.high_usd == pytest.approx(min(split.output_usd * (1 + hi), cap))
    assert a.high_usd > split.output_usd * (1 + confidence.BAND_PRICE[1])
    _, a2 = run([bp(1_000_000, 100_000, via=PUMP)], 10_000)
    assert a2.confidence == "medium"
    assert any("intermediate" in r for r in a2.reasons)


def test_concentrated_upside_grows_with_size_relative_to_liquidity():
    pools = [bp(1_000_000, 100_000, concentrated=True)]
    widths = []
    for amount in (1_000, 50_000, 300_000):
        split, a = run(pools, amount)
        widths.append(a.high_usd / split.output_usd - 1)
    assert widths[0] < widths[1] < widths[2]
    # tiny sell: price band plus a sliver of depth term
    assert widths[0] == pytest.approx(confidence.BAND_PRICE[1] + confidence.CONCENTRATED_DEPTH_SLOPE * 100 / 200_000, abs=1e-6)


def test_oversized_sell_is_low_confidence_up_to_paper_value():
    split, a = run([bp(1_000, 1_000)], 100_000)  # $10k paper into $2k of liquidity
    assert a.confidence == "low"
    assert any("larger than all the liquidity" in r for r in a.reasons)
    assert a.high_usd == pytest.approx(10_000 * (1 + confidence.BAND_PRICE[1]))


def test_small_approximated_share_keeps_high_confidence():
    _, a = run([bp(1_000_000, 100_000), bp(10_000, 1_000, concentrated=True, addr="c")], 10_000)
    assert a.confidence == "high"
    assert 0 < a.approx_share < confidence.APPROX_SHARE_MEDIUM


def test_stale_inputs_are_low_confidence():
    _, a = run([bp(1_000_000, 100_000)], 10_000, volume_24h_usd=0.0)
    assert a.confidence == "low"
    _, a = run([bp(1_000_000, 100_000)], 10_000, has_market_price=False)
    assert a.confidence == "low"


def test_range_high_never_exceeds_paper_value_plus_price_band():
    split, a = run([bp(1e12, 1e11)], 10)  # tiny sell into a huge pool: loss ~ fee only
    assert a.high_usd <= 10 * 0.1 * (1 + confidence.BAND_PRICE[1]) + 1e-9


def test_curve_sizes_span_position():
    sizes = curve_sizes_usd(5_000)
    assert sizes[0] == pytest.approx(10) and sizes[-1] == pytest.approx(5_000)
    assert sizes == sorted(sizes)
    assert curve_sizes_usd(20)[-1] == pytest.approx(100)  # small positions still get a readable curve


def test_analyse_position_is_consistent():
    pools = [bp(1_000_000, 100_000), bp(400_000, 40_000, concentrated=True, addr="c")]
    pos = analyse_position(pools, 50_000, has_market_price=True, volume_24h_usd=1_000.0)
    assert pos is not None
    assert pos.paper_usd == pytest.approx(5_000)
    assert [s.fraction for s in pos.sells] == [0.25, 0.5, 1.0]
    losses = [s.loss_pct for s in pos.sells]
    assert losses == sorted(losses) and losses[0] > 0
    assert sum(p.share_of_exit for p in pos.pools) == pytest.approx(1.0)
    assert [m.sell_usd for m in pos.max_sell] == sorted(m.sell_usd for m in pos.max_sell)
    assert pos.curve[-1].loss_pct == pytest.approx(pos.sells[-1].loss_pct)


def test_analyse_position_without_pools():
    assert analyse_position([], 100, has_market_price=True, volume_24h_usd=None) is None


def test_onchain_constant_product_pools_get_the_narrower_price_band():
    from dataclasses import replace
    pool = bp(1_000_000, 100_000)
    split, snap = run([pool], 100)
    _, live = run([replace(pool, onchain=True)], 100)
    assert live.low_usd > snap.low_usd and live.high_usd < snap.high_usd
    assert live.low_usd == pytest.approx(split.output_usd * (1 + confidence.BAND_PRICE_ONCHAIN[0]), rel=1e-3)


def test_jupiter_outside_our_range_widens_it_and_takes_the_cautious_figure():
    r = confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "high", 99.0)  # inside, but Jupiter pays less
    assert (r.estimate, r.low, r.high, r.confidence) == (99.0, 98.0, 101.0, "high") and "below" in r.reason
    same = confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "high", 99.95)  # rounding-size: ours stays
    assert same.reason is None and same.estimate == 100.0
    up = confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "high", 100.5)  # Jupiter pays more: ours stays
    assert up.reason is None and up.estimate == 100.0
    below = confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "high", 94.0)  # we promised 6% too much
    assert (below.estimate, below.low, below.high, below.confidence) == (94.0, 94.0, 101.0, "low")
    assert "6.4%" in below.reason  # model / Jupiter - 1, the same basis as the chip
    above = confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "high", 102.0)  # we're 2% cautious
    assert (above.estimate, above.low, above.high, above.confidence) == (100.0, 98.0, 102.0, "high")
    assert confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "medium", None).reason is None
    far_above = confidence.reconcile_with_jupiter(100.0, 98.0, 101.0, "high", 110.0)
    assert far_above.confidence == "medium" and far_above.estimate == 100.0


def test_exit_plan_splits_a_position_too_big_for_one_sell():
    # $100K pool, $20K position: one sell loses ~17%, pieces of ~1.2% of the pool stay under 3%.
    pos = analyse_position([bp(1_000_000, 100_000)], 200_000, has_market_price=True, volume_24h_usd=50_000.0)
    plan = pos.plan
    assert plan is not None and plan.budget_pct == 3.0
    assert plan.chunk_usd == pytest.approx(pos.max_sell[1].sell_usd)
    assert plan.sells * plan.chunk_usd >= pos.paper_usd > (plan.sells - 1) * plan.chunk_usd
    assert plan.loss_usd < plan.now_loss_usd
    assert plan.loss_usd <= pos.paper_usd * 0.03 + 1e-6
    assert plan.daily_usd == pytest.approx(5_000) and plan.days == 4
    # One plan per loss budget: a tighter budget means smaller pieces, more of them, less lost.
    by = {x.budget_pct: x for x in pos.plans}
    assert set(by) == {1.0, 3.0, 5.0} and by[3.0] == plan
    assert by[1.0].sells > by[3.0].sells > by[5.0].sells
    assert by[1.0].loss_usd < by[3.0].loss_usd < by[5.0].loss_usd


def test_no_plan_when_one_sell_fits_or_volume_unknown():
    small = analyse_position([bp(1_000_000, 100_000)], 1_000, has_market_price=True, volume_24h_usd=50_000.0)
    assert small.plan is None
    quiet = analyse_position([bp(1_000_000, 100_000)], 200_000, has_market_price=True, volume_24h_usd=None)
    assert quiet.plan is not None and quiet.plan.days is None


def test_a_rounding_size_jupiter_miss_widens_the_range_without_a_warning():
    r = confidence.reconcile_with_jupiter(100.0, 99.0, 100.0, "high", 100.05)
    assert r.reason is None and r.confidence == "high"
    assert (r.estimate, r.low, r.high) == (100.0, 99.0, 100.05)


def test_jupiter_headline_carries_into_the_full_sell_row_and_plan():
    from app.services.portfolio import follow_jupiter_headline
    pos = analyse_position([bp(1_000_000, 100_000)], 200_000, has_market_price=True, volume_24h_usd=50_000.0)
    model_full = pos.sells[-1].receive_usd
    jup = model_full * 0.95
    out = follow_jupiter_headline(pos, jup, jup * 0.99, model_full * 1.01)
    assert out.jupiter_adjusted
    assert out.sells[-1].receive_usd == jup
    assert out.sells[-1].loss_pct == pytest.approx((1 - jup / pos.paper_usd) * 100)
    assert out.sells[:-1] == pos.sells[:-1]
    assert out.plan is not None and out.plan.now_loss_usd == pytest.approx(pos.paper_usd - jup)
    assert all(p.now_loss_usd == pytest.approx(pos.paper_usd - jup) for p in out.plans)
