"""Public API (/api/v1): small, stable answers for other apps, built from the same checks as the site."""

from __future__ import annotations

from datetime import datetime, timezone

from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.schemas import MaxSafeAnswer
from app.services.token import trade_check

BUDGETS_PCT = (1.0, 3.0, 5.0)
PROBE_USD = 1_000.0  # any size works for finding the limit; this one is cheap to price
MIN_SAFE_USD = 10.0  # the curve starts at $10: below that, fees alone use the budget up


async def max_safe(
    cg: CoinGeckoClient, jup: JupiterClient, mint: str, budget: float, base_url: str, rpc: SolanaRPC | None = None
) -> MaxSafeAnswer:
    """Find the max safe size at `budget`, then check that exact size (with Jupiter's live round trip)."""
    probe = await trade_check(cg, jup, mint, PROBE_USD, rpc)
    common = dict(mint=mint, symbol=probe.token.symbol, budget_pct=budget,
                  generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    c = probe.check
    if c is None:
        return MaxSafeAnswer(**common, max_safe_usd=None, reason="No pool on Solana can sell you this token for SOL or stablecoins.",
                             report_url=f"{base_url}/token/{mint}", meta=probe.meta)
    size = next((m.sell_usd for m in c.max_safe if m.max_loss_pct == budget), None)
    if size is None or size < MIN_SAFE_USD:
        return MaxSafeAnswer(**common, max_safe_usd=None, confidence=c.confidence,
                             reason=f"Even a ${MIN_SAFE_USD:.0f} buy loses more than {budget:g}% getting in and out.",
                             report_url=f"{base_url}/token/{mint}", meta=probe.meta)
    at = await trade_check(cg, jup, mint, size, rpc)
    a, j = at.check, at.jupiter
    return MaxSafeAnswer(
        **common, max_safe_usd=round(size, 2),
        round_trip_pct=a.round_trip_pct if a else None,
        jupiter_round_trip_pct=j.round_trip_pct if j else None,
        jupiter_vs_range=j.vs_range if j else None,
        within_budget=a.round_trip_pct <= budget + 1e-9 if a else None,
        confidence=a.confidence if a else None,
        report_url=f"{base_url}/token/{mint}?usd={round(size)}",
        meta=at.meta,
    )
