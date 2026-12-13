"""Market cap next to what the pools could pay out within a 5% loss."""

from app.schemas import MaxSell
from app.services.token import exitable_cap

LIMITS = [MaxSell(max_loss_pct=1.0, sell_usd=1_000.0, share_of_position=None),
          MaxSell(max_loss_pct=3.0, sell_usd=5_000.0, share_of_position=None),
          MaxSell(max_loss_pct=5.0, sell_usd=380_000.0, share_of_position=None)]


def test_uses_market_cap_and_the_5pct_limit():
    e = exitable_cap({"market_cap_usd": "12400000", "fdv_usd": "15000000"}, LIMITS)
    assert e.cap_kind == "market cap" and e.cap_usd == 12_400_000
    assert e.exitable_usd == 380_000 and e.max_loss_pct == 5.0
    assert round(e.share, 4) == round(380_000 / 12_400_000, 4)


def test_falls_back_to_fdv_labelled_as_such():
    e = exitable_cap({"market_cap_usd": None, "fdv_usd": "1281455.77"}, LIMITS)
    assert e.cap_kind == "FDV" and e.cap_usd == 1281455.77


def test_no_cap_or_no_curve_means_no_number():
    assert exitable_cap({"market_cap_usd": None, "fdv_usd": None}, LIMITS) is None
    assert exitable_cap({"market_cap_usd": "0"}, LIMITS) is None
    assert exitable_cap({"market_cap_usd": "1000000"}, LIMITS[:2]) is None


def test_exitable_never_exceeds_the_cap():
    e = exitable_cap({"market_cap_usd": "100000"}, LIMITS)
    assert e.exitable_usd == 100_000 and e.share == 1.0
