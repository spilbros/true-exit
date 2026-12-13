"""Slippage receipt for a wallet: its largest swaps of the last 30 days, each priced
against the pool's market price just before it (core/receipt.py)."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.core import receipt as rc
from app.schemas import ReceiptLeg, ReceiptReport, ReceiptSwap, ReportMeta

log = logging.getLogger(__name__)

WINDOW_DAYS = 30
MAX_SWAPS = 40  # the largest swaps by size; each leg costs one pool-trades call
MAX_LEGS = 80
LOOKBACK_S = 900  # pool trades this far back are read; past 5 minutes a reference only counts as low
MIN_SWAP_USD = 1.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ends(swap: rc.Swap) -> tuple[str, str]:
    """(mint paid, mint received) for the whole transaction, across its legs."""
    ins = [(s.leg.other, s.leg.token) if s.leg.side == "buy" else (s.leg.token, s.leg.other) for s in swap.legs]
    froms, tos = {a for a, _ in ins}, {b for _, b in ins}
    paid = next((a for a, _ in ins if a not in tos), ins[0][0])
    got = next((b for _, b in ins if b not in froms), ins[-1][1])
    return paid, got


async def build_receipt(cg: CoinGeckoClient, jup: JupiterClient, wallet: str, **_) -> ReceiptReport:
    started = time.monotonic()
    now = int(time.time())
    records = await cg.wallet_trades(wallet, now - WINDOW_DAYS * 86400, now)
    swaps = [s for s in rc.group_swaps(records) if s.volume_usd >= MIN_SWAP_USD]
    top, legs = [], 0
    for s in swaps:
        if len(top) >= MAX_SWAPS or legs + len(s.legs) > MAX_LEGS:
            break
        top.append(s)
        legs += len(s.legs)

    async def score(sl: rc.ScoredLeg) -> None:
        leg = sl.leg
        if not leg.pool:
            return
        try:
            trades = await cg.pool_trades_range(leg.pool, int(leg.ts) - LOOKBACK_S, int(leg.ts))
        except Exception as e:  # one pool failing leaves that swap unscored, not the receipt
            log.warning("receipt %s: pool %s trades failed: %s", wallet, leg.pool, type(e).__name__)
            return
        sl.ref = rc.reference(leg, trades)

    await asyncio.gather(*(score(sl) for s in top for sl in s.legs))

    mints = sorted({m for s in top for sl in s.legs for m in (sl.leg.token, sl.leg.other) if m})
    try:
        meta = await cg.tokens_multi(mints) if mints else {}
    except Exception:
        meta = {}
    sym = lambda m: (meta.get(m) or {}).get("symbol") or (m[:4] + "…")  # noqa: E731

    out = []
    for s in top:
        paid, got = _ends(s)
        out.append(ReceiptSwap(
            tx=s.tx, time=_iso(s.ts), paid_symbol=sym(paid), paid_mint=paid, got_symbol=sym(got), got_mint=got,
            volume_usd=s.volume_usd, cost_usd=s.cost_usd, cost_pct=s.cost_pct, confidence=s.confidence,
            ref_age_s=max((sl.ref.age_s for sl in s.legs if sl.ref), default=None),
            legs=[ReceiptLeg(
                pool=sl.leg.pool, dex=sl.leg.dex, side=sl.leg.side, token_symbol=sym(sl.leg.token),
                fill_price=sl.leg.price, ref_price=sl.ref.mid if sl.ref else None,
                price_unit=sym(sl.leg.other) if sl.leg.in_quote else "USD",
                volume_usd=sl.leg.volume_usd, cost_usd=sl.cost_usd,
                ref_age_s=sl.ref.age_s if sl.ref else None, two_sided=sl.ref.two_sided if sl.ref else None,
                confidence=sl.ref.confidence if sl.ref else None,
            ) for sl in s.legs],
        ))
    t = rc.totals(top)
    out.sort(key=lambda x: (x.cost_usd is None, -(x.cost_usd or 0)))
    return ReceiptReport(
        wallet=wallet,
        days=WINDOW_DAYS,
        swaps_found=len(swaps),
        volume_found_usd=sum(s.volume_usd for s in swaps),
        swaps_checked=len(top),
        volume_checked_usd=sum(s.volume_usd for s in top),
        counted_swaps=t.swaps,
        counted_volume_usd=t.volume_usd,
        overpaid_usd=t.cost_usd,
        overpaid_pct=t.cost_pct,
        low_swaps=t.low_swaps,
        low_overpaid_usd=t.low_cost_usd,
        unscored_swaps=t.unscored,
        swaps=out,
        meta=ReportMeta(
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            duration_ms=int((time.monotonic() - started) * 1000),
            coingecko_calls=cg.calls,
            coingecko_cache_hits=cg.cache_hits,
            jupiter_calls=jup.calls,
        ),
    )
