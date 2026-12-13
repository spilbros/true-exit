"""Slippage receipt: reference price from the pool's trades before a swap, cost per leg,
grouping of routed swaps by transaction."""

import pytest

from app.core import receipt as rc

TOKEN = "Tok1111111111111111111111111111111111111111"
SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def trade(kind, price, block, ts, vol=100.0, tx=None, pool="P1", token=TOKEN, other=SOL, usd_price=None):
    """A CoinGecko trade record; `price` is the base token in the quote token."""
    base = {"price_to_in_currency_token" if kind == "buy" else "price_from_in_currency_token": str(price),
            "price_to_in_usd" if kind == "buy" else "price_from_in_usd": str(usd_price or price * 100)}
    a = {
        "kind": kind, "block_number": block, "block_timestamp": f"2026-12-10T12:{ts // 60:02d}:{ts % 60:02d}Z",
        "tx_hash": tx or f"tx{block}", "pool_address": pool, "pool_dex": "pumpswap", "volume_in_usd": str(vol),
        "from_token_address": other if kind == "buy" else token, "to_token_address": token if kind == "buy" else other,
        **base,
    }
    return {"attributes": a}


def leg(*a, **k):
    return rc.Leg.parse(trade(*a, **k))


def test_reference_is_mid_of_last_buy_and_sell_in_earlier_blocks():
    swap = leg("buy", 1.05, 100, 600)
    pool = [
        trade("buy", 9.99, 100, 600),  # same block (our own or a sandwich): never the reference
        trade("buy", 1.02, 99, 590),
        trade("sell", 0.98, 98, 580),
        trade("sell", 0.50, 90, 100),  # older than the latest sell: ignored
    ]
    ref = rc.reference(swap, pool)
    assert ref.mid == pytest.approx(1.00)
    assert ref.two_sided and ref.confidence == "high"
    assert ref.age_s == pytest.approx(20)


def test_one_sided_or_stale_reference_is_low_confidence():
    swap = leg("buy", 1.05, 100, 1800)
    assert rc.reference(swap, [trade("buy", 1.0, 99, 1790)]).confidence == "low"  # one side only
    stale = rc.reference(swap, [trade("buy", 1.0, 99, 1790), trade("sell", 1.0, 98, 1790 - 1000)])
    assert stale.two_sided is False  # the sell is too far from the buy to pair with it
    medium = rc.reference(swap, [trade("buy", 1.0, 99, 1700), trade("sell", 1.0, 98, 1600)])
    assert medium.confidence == "medium"


def test_no_trade_before_means_no_reference():
    swap = leg("sell", 1.0, 100, 600)
    assert rc.reference(swap, [trade("buy", 1.0, 101, 610)]) is None


def test_cost_buy_and_sell():
    # buy $105 at 1.05 when the mid is 1.00: the tokens are worth $100, overpaid $5
    assert rc.leg_cost_usd(leg("buy", 1.05, 1, 0, vol=105), 1.0) == pytest.approx(5.0)
    # sell for $95 at 0.95 when the mid is 1.00: the tokens were worth $100, lost $5
    assert rc.leg_cost_usd(leg("sell", 0.95, 1, 0, vol=95), 1.0) == pytest.approx(5.0)
    # filled better than the mid: negative cost
    assert rc.leg_cost_usd(leg("buy", 0.99, 1, 0, vol=99), 1.0) < 0


def test_routed_swap_is_one_transaction_sized_by_its_first_hop():
    recs = [
        trade("sell", 1.0, 50, 0, vol=200, tx="A", pool="SOLUSDC", token=SOL, other=USDC),
        trade("buy", 2.0, 50, 0, vol=198, tx="A", pool="P1", other=USDC),
        trade("sell", 1.0, 40, 0, vol=50, tx="B"),
    ]
    swaps = rc.group_swaps(recs)
    assert [s.tx for s in swaps] == ["A", "B"]
    assert swaps[0].volume_usd == 200 and len(swaps[0].legs) == 2
    assert swaps[0].cost_usd is None  # unscored until every leg has a reference
    swaps[0].legs[0].ref = rc.Reference(1.0, 10, True, "high")
    swaps[0].legs[1].ref = rc.Reference(1.9, 500, True, "medium")
    assert swaps[0].confidence == "medium"  # the weakest leg
    assert swaps[0].cost_usd == pytest.approx(198 * (1 - 1.9 / 2.0))


def test_totals_count_only_confident_swaps():
    recs = [trade("buy", 1.1, 10, 0, vol=110, tx="H"), trade("buy", 1.1, 11, 0, vol=110, tx="L"),
            trade("buy", 1.1, 12, 0, vol=110, tx="U")]
    s = {x.tx: x for x in rc.group_swaps(recs)}
    s["H"].legs[0].ref = rc.Reference(1.0, 5, True, "high")
    s["L"].legs[0].ref = rc.Reference(1.0, 5, False, "low")
    t = rc.totals(list(s.values()))
    assert t.swaps == 1 and t.cost_usd == pytest.approx(10) and t.volume_usd == 110
    assert t.low_swaps == 1 and t.low_cost_usd == pytest.approx(10)
    assert t.unscored == 1
    assert t.cost_pct == pytest.approx(10 / 110 * 100)


def test_unusable_records_are_skipped():
    assert rc.Leg.parse({"attributes": {"kind": "buy"}}) is None
    assert rc.Leg.parse({"attributes": {"kind": "transfer"}}) is None


def test_usd_fallback_never_mixes_with_quote_prices():
    swap = rc.Leg.parse({"attributes": {**trade("buy", 1.0, 100, 600)["attributes"], "price_to_in_currency_token": None}})
    assert swap.in_quote is False
    assert rc.reference(swap, [trade("buy", 1.0, 99, 590), trade("sell", 1.0, 98, 580)]) is None


def test_parallel_split_adds_up_chain_counts_first_hop():
    parallel = rc.group_swaps([trade("buy", 1.0, 50, 0, vol=4954, tx="P", pool="A"),
                               trade("buy", 1.0, 50, 0, vol=5577, tx="P", pool="B")])[0]
    assert parallel.volume_usd == pytest.approx(4954 + 5577)
    assert parallel.ends == (SOL, TOKEN)
    chain = rc.group_swaps([trade("sell", 1.0, 50, 0, vol=200, tx="C", pool="SOLUSDC", token=SOL, other=USDC),
                            trade("buy", 1.0, 50, 0, vol=199, tx="C", pool="P1", other=USDC)])[0]
    assert chain.volume_usd == 200  # SOL -> USDC -> token: only the SOL going in
    assert chain.ends == (SOL, TOKEN)


def test_swap_paid_in_two_tokens_counts_what_came_out():
    mixed = rc.group_swaps([trade("buy", 1.0, 50, 0, vol=983, tx="M", pool="SOLUSDC", token=SOL, other=USDC),
                            trade("buy", 1.0, 50, 0, vol=7995, tx="M", pool="P1")])[0]
    # USDC -> SOL ($983), then SOL (the wallet's own plus the swapped) -> token ($7,995)
    assert mixed.volume_usd == 7995
