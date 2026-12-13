"""Confidence level and value range for an exit estimate. Pure functions, no I/O.

The exit model is exact for constant-product pools and approximate elsewhere.
Instead of a single number we report a range whose width depends on which kind
of pools the sell is routed through, weighted by the USD each pool returns.

A band (lo, hi) means the real outcome is expected within
[estimate * (1 + lo), estimate * (1 + hi)]. Bands are the p10..p90 of
Jupiter / model - 1 measured with scripts/accuracy.py (58 tokens x 5 sizes,
10 Dec 2026):

- Every pool carries the price band: CoinGecko's price sits between -1.6% and
  +0.8% of the price Jupiter fills at (p10..p90), whatever the pool type.
- Concentrated (CLMM/DLMM) pools hold more depth near the price than the virtual
  constant-product pool we model them with, so the model under-estimates and the
  gap grows with the sell's size relative to the pools' liquidity: about +2% at
  2% of liquidity, +8% at 10%, +30% at 30%. The upper bound grows by
  CONCENTRATED_DEPTH_SLOPE x size / liquidity.
- Constant-product pools are exact up to the price band; large sells widen it
  both ways (CP_DEPTH_SLOPE): Jupiter sometimes finds routes we don't see.
- The upper end is capped at the paper value plus the price band: Jupiter can
  pay more than the paper value when CoinGecko's price lags.
- Calibrated on one sample, checked on two holdout samples of different tokens.
  Recalibrated 11 Dec 2026 after on-chain reserves (BAND_PRICE_ONCHAIN, slopes) on a
  liquidity-stratified run; the published run uses different tokens (--offset).
- Two-hop routes: the second hop is not modelled; few in the sample, band kept
  wide.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from app.core.exit_model import pool_output_usd
from app.core.pools import BuiltPool

Confidence = Literal["high", "medium", "low"]

BAND_PRICE = (-0.02, 0.015)  # reference-price error, applies to every pool
# Constant-product pools read on-chain: reserves and fee are exact, the reference price is
# their own, so only quote timing and SOL conversion remain (calibrated 11 Dec 2026 on a
# 98-token run stratified by liquidity: 99% in range, median width 3.7% -> 2.3%).
BAND_PRICE_ONCHAIN = (-0.0125, 0.0075)
CP_DEPTH_SLOPE = (0.08, 0.05)  # extra (downside, upside) per unit of size / liquidity
CONCENTRATED_DEPTH_SLOPE = 2.5  # extra upside per unit of size / liquidity
# A sell larger than all the liquidity CoinGecko reports: the snapshot misses depth
# Jupiter can reach (seen 2-400x off), so the upper end is left at the paper value.
OVERSIZED_RATIO = 1.0
BAND_TWO_HOP = (-0.05, 0.12)
# Through a thin pair token outside the vetted list (e.g. si.gov -> SI -> USDC,
# see BuiltPool.unknown_via): the second hop's depth is unknown and Jupiter paid 0-19% less than the model on the
# tokens we measured (10 Dec 2026), never more.
BAND_UNKNOWN_VIA = (-0.25, 0.03)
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
    # The part of the band that is reference-price error (output-weighted). It cancels in
    # a round trip, where the buy and the sell-back meet the same price.
    price_lo: float = 0.0
    price_hi: float = 0.0


def price_band(b: BuiltPool) -> tuple[float, float]:
    """The reference-price part of a pool's band: it cancels in a round trip.
    A two-hop pool's extra band doesn't: converting USDC into the intermediate token and
    back pays that token's pool fees and spread on both legs (seen 13 Dec 2026: Jupiter
    buys ADAM via USDC -> cbBTC -> WBTC -> ADAM, 0.5-0.8% fewer tokens than the model)."""
    return BAND_PRICE_ONCHAIN if b.onchain and not b.pool.concentrated and not b.two_hop else BAND_PRICE


def band(b: BuiltPool, size_to_liquidity: float) -> tuple[float, float]:
    """Error band for the part of a sell routed through `b`.

    `size_to_liquidity` is the whole sell's USD size over the total liquidity of
    the token's pools.
    """
    lo, hi = BAND_PRICE
    if b.unknown_via:
        return min(lo, BAND_UNKNOWN_VIA[0]), max(hi, BAND_UNKNOWN_VIA[1])
    if b.two_hop:
        return min(lo, BAND_TWO_HOP[0]), max(hi, BAND_TWO_HOP[1])
    if b.pool.concentrated:
        return lo, hi + CONCENTRATED_DEPTH_SLOPE * size_to_liquidity
    if b.onchain:
        lo, hi = BAND_PRICE_ONCHAIN
    return lo - CP_DEPTH_SLOPE[0] * size_to_liquidity, hi + CP_DEPTH_SLOPE[1] * size_to_liquidity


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
    liquidity = sum(b.pool.liquidity_usd for b in pools)
    ratio = paper_usd / liquidity if liquidity > 0 else 0.0
    bands = [band(b, ratio) for b in pools]
    lo = sum(o / total * bd[0] for bd, o in zip(bands, outs))
    hi = sum(o / total * bd[1] for bd, o in zip(bands, outs))
    price_lo = sum(o / total * price_band(b)[0] for b, o in zip(pools, outs))
    price_hi = sum(o / total * price_band(b)[1] for b, o in zip(pools, outs))
    approx = sum(o for b, o in zip(pools, outs) if b.two_hop or b.pool.concentrated) / total

    reasons: list[str] = []
    if not has_market_price:
        reasons.append("No trades in the last 24h: CoinGecko has no current price.")
    if volume_24h_usd is not None and volume_24h_usd <= 0:
        reasons.append("Zero trading volume in the last 24h.")
    if ratio > OVERSIZED_RATIO:
        reasons.append("This sell is larger than all the liquidity CoinGecko reports for the token.")
        hi = math.inf
    if reasons:
        confidence: Confidence = "low"
        lo, hi = min(lo, BAND_LOW[0]), max(hi, BAND_LOW[1])
    elif approx > APPROX_SHARE_MEDIUM:
        confidence = "medium"
        if any(b.unknown_via for b, o in zip(pools, outs) if o > 0):
            reasons.append("Part of the sell goes through another small token whose own liquidity we don't model.")
        elif any(b.two_hop for b, o in zip(pools, outs) if o > 0):
            reasons.append("Part of the sell goes through an intermediate token (two-hop route).")
        if any(b.pool.concentrated for b, o in zip(pools, outs) if o > 0):
            reasons.append("Part of the sell goes through concentrated-liquidity pools, which are approximated.")
    else:
        confidence = "high"

    # Selling returns at most the on-screen value, give or take the price error.
    cap = paper_usd * (1 + BAND_PRICE[1]) if paper_usd > 0 else math.inf
    high_usd = min(output_usd * (1 + hi), cap)
    low_usd = max(0.0, output_usd * (1 + lo))  # depth slopes on a huge sell can push the band below -100%
    return Assessment(confidence, low_usd, max(high_usd, output_usd), tuple(reasons), approx, price_lo, price_hi)


# Beyond this gap between our estimate and an out-of-range Jupiter quote, confidence is low.
JUPITER_GAP_LOW_PCT = 3.0
JUPITER_GAP_SILENT_PCT = 0.1
_WEAKER: dict[Confidence, Confidence] = {"high": "medium", "medium": "low", "low": "low"}


@dataclass(frozen=True)
class Reconciled:
    estimate: float
    low: float
    high: float
    confidence: Confidence
    reason: str | None  # None: Jupiter's quote fell inside our range, nothing changed


def reconcile_with_jupiter(
    estimate: float, low: float, high: float, confidence: Confidence, quote: float | None
) -> Reconciled:
    """Never show a range that excludes the live Jupiter quote next to it, and never a
    headline above what Jupiter pays.

    When Jupiter pays less than our estimate (by more than a rounding-size gap), the
    headline is Jupiter's figure, the more cautious one, wherever the quote falls.
    When the quote falls outside our range, the range is also widened to cover it and
    confidence drops (to low beyond JUPITER_GAP_LOW_PCT). The raw model figure stays in
    JupiterCheck.model_usd, and the accuracy page scores the raw model.
    """
    if quote is None or estimate <= 0:
        return Reconciled(estimate, low, high, confidence, None)
    gap = abs(estimate / quote - 1) * 100 if quote > 0 else math.inf  # same basis as JupiterCheck.diff_pct
    if low <= quote <= high:
        if quote < estimate and gap >= JUPITER_GAP_SILENT_PCT:
            return Reconciled(quote, low, high, confidence,
                              f"Jupiter's live quote is {gap:.1f}% below our pool model: showing Jupiter's figure, "
                              "the more cautious one.")
        return Reconciled(estimate, low, high, confidence, None)
    if gap < JUPITER_GAP_SILENT_PCT:  # a rounding-size miss: cover it, but it's not worth a warning
        return Reconciled(estimate, min(low, quote), max(high, quote), confidence, None)
    if quote > high:  # we were cautious: only a large gap says the model missed something
        conf = _WEAKER[confidence] if gap > JUPITER_GAP_LOW_PCT else confidence
    else:  # we promised more than Jupiter pays
        conf = "low" if gap > JUPITER_GAP_LOW_PCT else _WEAKER[confidence]
    return Reconciled(
        estimate=min(estimate, quote),
        low=min(low, quote),
        high=max(high, quote),
        confidence=conf,
        reason=f"Our pool model and Jupiter's live quote differ by {gap:.1f}%: "
               "showing the more cautious figure, with a range that covers both.",
    )
