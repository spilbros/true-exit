"""Confidence level and value range for an exit estimate. Pure functions, no I/O.

The exit model is exact for constant-product pools and approximate elsewhere.
Instead of a single number we report a range whose width depends on which kind
of pools the sell is routed through, weighted by the USD each pool returns.

Error bands are model-vs-Jupiter differences measured with scripts/probe.py on
live tokens (Dec 2026); scripts/accuracy.py re-measures them on a larger sample.
A band (lo, hi) means the real outcome is expected within
[estimate * (1 + lo), estimate * (1 + hi)]. The model tends to under-estimate on
concentrated and two-hop routes, so those bands lean upward.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.core.exit_model import pool_output_usd
from app.core.pools import BuiltPool

Confidence = Literal["high", "medium", "low"]

BAND_CONSTANT_PRODUCT = (-0.01, 0.01)  # measured within +-0.3%
BAND_CONCENTRATED = (-0.03, 0.06)  # measured -5%..+2% (model / Jupiter - 1)
BAND_TWO_HOP = (-0.05, 0.12)  # measured down to -10%
BAND_LOW = (-0.25, 0.25)  # stale price or no volume: the inputs themselves are unreliable

# Share of the returned USD routed through approximated pools above which the
# estimate is no longer "high" confidence.
APPROX_SHARE_MEDIUM = 0.10


@dataclass(frozen=True)
class Assessment:
    confidence: Confidence
    low_usd: float
    high_usd: float
    reasons: tuple[str, ...]
    approx_share: float  # share of output routed through CLMM/DLMM or two-hop pools


def _band(b: BuiltPool) -> tuple[float, float]:
    if b.two_hop:
        return BAND_TWO_HOP
    if b.pool.concentrated:
        return BAND_CONCENTRATED
    return BAND_CONSTANT_PRODUCT


def assess(
    pools: list[BuiltPool],
    amounts: tuple[float, ...],
    output_usd: float,
    paper_usd: float,
    *,
    has_market_price: bool,
    volume_24h_usd: float | None,
) -> Assessment:
    """Confidence and range for selling `amounts[i]` tokens into `pools[i]`."""
    if output_usd <= 0 or not pools:
        return Assessment("low", 0.0, 0.0, ("No pool can absorb this sell.",), 0.0)

    outs = [pool_output_usd(b.pool, a) for b, a in zip(pools, amounts)]
    total = sum(outs) or output_usd
    lo = sum(o / total * _band(b)[0] for b, o in zip(pools, outs))
    hi = sum(o / total * _band(b)[1] for b, o in zip(pools, outs))
    approx = sum(o for b, o in zip(pools, outs) if b.two_hop or b.pool.concentrated) / total

    reasons: list[str] = []
    if not has_market_price:
        reasons.append("No trades in the last 24h: CoinGecko has no current price.")
    if volume_24h_usd is not None and volume_24h_usd <= 0:
        reasons.append("Zero trading volume in the last 24h.")
    if reasons:
        confidence: Confidence = "low"
        lo, hi = min(lo, BAND_LOW[0]), max(hi, BAND_LOW[1])
    elif approx > APPROX_SHARE_MEDIUM:
        confidence = "medium"
        if any(b.two_hop for b, o in zip(pools, outs) if o > 0):
            reasons.append("Part of the sell goes through an intermediate token (two-hop route).")
        if any(b.pool.concentrated for b, o in zip(pools, outs) if o > 0):
            reasons.append("Part of the sell goes through concentrated-liquidity pools, which are approximated.")
    else:
        confidence = "high"

    # Selling never returns more than the on-screen value at the market price.
    high_usd = min(output_usd * (1 + hi), paper_usd) if paper_usd > 0 else output_usd * (1 + hi)
    return Assessment(confidence, output_usd * (1 + lo), max(high_usd, output_usd), tuple(reasons), approx)
