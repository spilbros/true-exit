from datetime import datetime, timedelta, timezone

from app.core import risk

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)
WALLET = "Wallet111"
SAFE_INFO = {"mint_authority": "no", "freeze_authority": "no", "is_honeypot": "unknown",
             "developer_holding_percentage": "0.0"}


def assess(**kw):
    args = dict(info=SAFE_INFO, holders=None, wallet=WALLET, exit_liquidity_usd=500_000,
                has_market_price=True, events_by_pool={}, tracked_liquidity_usd=0.0, now=NOW)
    args.update(kw)
    return risk.assess(**args)


def codes(report):
    return {f.code: f.severity for f in report.flags}


def holder(addr, pct, label=None, rank=1):
    return {"address": addr, "percentage": str(pct), "label": label, "rank": rank}


def event(kind, usd, days_ago, tx="tx"):
    ts = (NOW - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
    return {"attributes": {"kind": kind, "volume_in_usd": str(usd), "block_timestamp": ts, "tx_hash": tx}}


def test_safe_token_has_no_flags_and_reports_missing_data_as_unavailable():
    r = assess()
    assert r.flags == []
    assert r.checks["mint_authority"] == "ok"
    assert r.checks["holder_concentration"] == "unavailable"
    assert r.checks["liquidity_removal"] == "unavailable"


def test_active_authorities_are_high_severity():
    r = assess(info={**SAFE_INFO, "mint_authority": "yes", "freeze_authority": "yes"})
    assert codes(r) == {"mint_authority": "high", "freeze_authority": "high"}
    assert r.checks["mint_authority"] == "flagged"


def test_missing_info_is_unavailable_not_ok():
    r = assess(info=None)
    assert r.checks["mint_authority"] == r.checks["freeze_authority"] == "unavailable"


def test_concentration_ignores_labeled_pools_and_own_wallet():
    holders = [holder("LP", 60, label="LP"), holder(WALLET, 30, rank=2)] + [holder(f"w{i}", 2) for i in range(12)]
    r = assess(holders=holders)
    # LP and own wallet excluded: top 10 others hold 20% -> no concentration flag.
    assert "holder_concentration" not in codes(r)
    assert codes(r)["own_share"] == "info"
    assert r.checks["holder_concentration"] == "ok"


def test_concentration_thresholds():
    assert codes(assess(holders=[holder(f"w{i}", 3) for i in range(10)]))["holder_concentration"] == "medium"
    assert codes(assess(holders=[holder(f"w{i}", 6) for i in range(10)]))["holder_concentration"] == "high"


def test_thin_liquidity_and_missing_price():
    r = assess(exit_liquidity_usd=5_000, has_market_price=False)
    assert codes(r) == {"thin_liquidity": "high", "no_recent_trades": "medium"}
    assert codes(assess(exit_liquidity_usd=30_000))["thin_liquidity"] == "medium"


def test_liquidity_removal_counts_net_withdrawals_in_the_last_week():
    events = [event("remove", 40_000, 1, "big"), event("add", 5_000, 2), event("remove", 90_000, 10, "old")]
    r = assess(events_by_pool={"pool": events, "clmm": None}, tracked_liquidity_usd=65_000)
    # net 35k withdrawn; liquidity a week ago ~100k -> 35% -> high. The 10-day-old event is ignored.
    flag = next(f for f in r.flags if f.code == "liquidity_removed")
    assert flag.severity == "high"
    assert flag.links == ("https://solscan.io/tx/big",)


def test_liquidity_additions_do_not_flag():
    r = assess(events_by_pool={"pool": [event("add", 50_000, 1)]}, tracked_liquidity_usd=100_000)
    assert "liquidity_removed" not in codes(r)
    assert r.checks["liquidity_removal"] == "ok"


def test_flags_sorted_by_severity():
    r = assess(info={**SAFE_INFO, "mint_authority": "yes"}, exit_liquidity_usd=30_000,
               holders=[holder(WALLET, 5)])
    assert [f.severity for f in r.flags] == ["high", "medium", "info"]


def test_exit_cost_flags_follow_the_loss_at_this_size():
    from app.core.risk import RiskReport, exit_cost_flags

    for loss, status, severity in ((4.0, "ok", None), (12.0, "flagged", "medium"), (35.0, "flagged", "high")):
        r = RiskReport()
        exit_cost_flags(loss, "Selling your whole position", r)
        assert r.checks["exit_cost"] == status
        assert [f.severity for f in r.flags] == ([severity] if severity else [])


def test_range_position():
    from app.schemas import range_position
    assert range_position(None, 1, 2) is None
    assert range_position(0.9, 1, 2) == "below"
    assert range_position(1.5, 1, 2) == "inside"
    assert range_position(2.1, 1, 2) == "above"


def test_issuer_stablecoin_authority_is_a_note_not_a_flag():
    from app.core.risk import RiskReport, authority_flags
    r = RiskReport()
    authority_flags({"mint_authority": "yes", "freeze_authority": "yes"}, r, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
    assert [f.severity for f in r.flags] == ["info"] and "Circle" in r.flags[0].detail
    assert r.checks["mint_authority"] == "ok" and r.checks["freeze_authority"] == "ok"
    other = RiskReport()
    authority_flags({"mint_authority": "yes", "freeze_authority": "no"}, other, "SomeMint")
    assert other.flags[0].severity == "high"
