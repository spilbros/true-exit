from app.core.pools import NATIVE_SOL, SOL
from app.schemas import Holding
from app.services.portfolio import merge_native_sol, spam_reason


def _holding(status: str = "analysed", checks: dict | None = None) -> Holding:
    return Holding(
        mint="m", symbol="X", name="X", balance=1.0, price_usd=1.0, paper_usd=100.0, status=status,
        receive_usd=0.0, receive_low_usd=0.0, receive_high_usd=0.0, loss_usd=100.0, loss_pct=100.0,
        checks=checks or {}, solscan_url="",
    )


def test_thin_pools_are_spam():
    assert spam_reason(_holding("analysed"), 400.0) is not None
    assert spam_reason(_holding("no_route"), 0.0) == "No pool holds any liquidity for it."
    assert spam_reason(_holding("not_tradable"), 999.0) is not None


def test_real_liquidity_is_not_spam_even_when_blocked():
    # A token Jupiter blocks but with real pools is a trapped position, not spam.
    assert spam_reason(_holding("not_tradable"), 50_000.0) is None
    assert spam_reason(_holding("analysed"), 1_000.0) is None


def test_honeypot_is_spam_whatever_the_liquidity():
    assert spam_reason(_holding("analysed", {"honeypot": "flagged"}), 1e6) is not None


def test_cash_error_and_jupiter_routes_are_never_spam():
    assert spam_reason(_holding("cash"), None) is None
    assert spam_reason(_holding("error"), None) is None
    assert spam_reason(_holding("jupiter_only"), 0.0) is None


def test_native_and_wrapped_sol_merge_into_one_holding():
    out = merge_native_sol([
        {"address": "A", "value_usd": "50", "balance": "1"},
        {"address": NATIVE_SOL, "symbol": "SOL", "value_usd": "300", "balance": "2", "decimals": 9},
        {"address": SOL, "symbol": "WSOL", "value_usd": "150", "balance": "1", "decimals": 9},
    ])
    assert [b["address"] for b in out] == [SOL, "A"]
    assert out[0]["balance"] == 3.0 and out[0]["value_usd"] == 450.0 and out[0]["symbol"] == "SOL"


def test_no_sol_leaves_balances_alone():
    bs = [{"address": "A", "value_usd": "5"}]
    assert merge_native_sol(bs) is bs
