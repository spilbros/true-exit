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


# --- Jupiter finds no route for the whole position ---------------------------

import asyncio  # noqa: E402

import pytest  # noqa: E402
from datetime import UTC, datetime  # noqa: E402

from app.core import risk  # noqa: E402
from app.core.exit_model import Pool  # noqa: E402
from app.core.pools import USDC as _USDC, BuiltPool  # noqa: E402
from app.services import portfolio  # noqa: E402
from app.services.liquidity import TokenLiquidity  # noqa: E402
from app.services.token import TokenContext  # noqa: E402

MINT = "Mint111111111111111111111111111111111111111"


class _CG:
    async def token(self, mint):
        return {"price_usd": "1.0"}


class _Jup:
    """Full-size quote fails with NO_ROUTES_FOUND; the small probe returns `probe`."""

    def __init__(self, probe):
        self.probe, self.asked = probe, []

    async def sell_quote(self, mint, amount, decimals):
        self.asked.append(amount)
        return (None, "NO_ROUTES_FOUND") if len(self.asked) == 1 else (self.probe, None if self.probe else "NO_ROUTES_FOUND")


def _analysed(monkeypatch, probe):
    pool = BuiltPool(Pool("p", "raydium-clmm", 400_000.0, 400_000.0, 1.0, 0.0001, True), "dex default", _USDC)

    async def ctx(*a, **k):
        return TokenContext(TokenLiquidity(pools=[pool], volume_24h_usd=0.0), risk.RiskReport())

    monkeypatch.setattr(portfolio, "load_context", ctx)
    jup = _Jup(probe)
    b = {"address": MINT, "balance": 1_000.0, "decimals": 6, "price_usd": 1.0, "value_usd": 1_000.0, "symbol": "X"}
    return asyncio.run(portfolio.analyse_holding(_CG(), jup, b, None, datetime.now(UTC))), jup


def test_no_route_at_any_size_counts_as_zero(monkeypatch):
    # A copycat stablecoin: a big "pool" nobody trades against, Jupiter won't touch it.
    h, jup = _analysed(monkeypatch, probe=None)
    assert h.status == "no_route" and h.receive_usd == 0 and h.loss_pct == 100
    assert jup.asked[1] == pytest.approx(10.0)  # probed with $10 worth
    assert "not even $10" in h.status_detail


def test_no_route_only_for_the_full_size_keeps_the_estimate_at_low_confidence(monkeypatch):
    h, _ = _analysed(monkeypatch, probe=9.9)
    assert h.status == "analysed" and h.receive_usd > 0
    assert h.exit.confidence == "low"
    assert any("no route for the whole position" in r for r in h.exit.confidence_reasons)
