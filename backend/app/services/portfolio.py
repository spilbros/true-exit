"""Portfolio Exit Report: for every token in a wallet, what selling it really returns."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from app.clients.coingecko import CoinGeckoClient, NotTracked
from app.clients.jupiter import JupiterClient
from app.core import risk
from app.core.pools import CASH_MINTS
from app.core.position import analyse_position
from app.schemas import Flag, Holding, JupiterCheck, PortfolioReport, ReportMeta
from app.services.liquidity import load_token_liquidity

log = logging.getLogger(__name__)

MAX_ANALYSED_TOKENS = 20  # by value; the rest are counted as skipped
DUST_USD = 1.0
JUPITER_FLAG_DIFF_PCT = 20.0
LIQUIDITY_EVENT_POOLS = 3  # largest tracked (pumpswap) pools checked per token
TRACKED_EVENT_DEXES = frozenset({"pumpswap"})  # Solana DEXes CoinGecko has liquidity events for
HOLDING_YOU_MIN_LOSS_PCT = 2.0
HOLDING_YOU_MAX = 3
SOLSCAN_TOKEN = "https://solscan.io/token/"


def _f(v: object) -> float | None:
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


async def _events(cg: CoinGeckoClient, pool: str) -> list[dict] | None:
    try:
        return await cg.liquidity_events(pool)
    except NotTracked:
        return None


async def analyse_holding(
    cg: CoinGeckoClient, jup: JupiterClient, b: dict, wallet: str | None, now: datetime
) -> Holding:
    mint, balance = b["address"], float(b["balance"])
    price = _f(b.get("price_usd"))
    paper = _f(b.get("value_usd")) or 0.0
    base = dict(
        mint=mint, symbol=b.get("symbol") or "?", name=b.get("name") or "", balance=balance,
        price_usd=price, paper_usd=paper, solscan_url=SOLSCAN_TOKEN + mint,
    )
    if mint in CASH_MINTS:
        return Holding(
            **base, status="cash", status_detail="SOL and stablecoins are counted at face value.",
            receive_usd=paper, receive_low_usd=paper, receive_high_usd=paper, loss_usd=0.0, loss_pct=0.0,
        )

    liq, info, holders = await asyncio.gather(
        load_token_liquidity(cg, mint, price),
        cg.token_info(mint),
        cg.top_holders(mint),
        return_exceptions=True,
    )
    if isinstance(liq, BaseException):
        log.warning("liquidity for %s failed: %r", mint, liq)
        return Holding(
            **base, status="error", status_detail="Could not load pool data from CoinGecko.",
            receive_usd=0.0, receive_low_usd=0.0, receive_high_usd=0.0, loss_usd=0.0, loss_pct=0.0,
        )
    info = None if isinstance(info, BaseException) else info
    holders = None if isinstance(holders, BaseException) else holders

    pos = analyse_position(liq.pools, balance, has_market_price=price is not None, volume_24h_usd=liq.volume_24h_usd)

    tracked = sorted(
        (bp for bp in liq.pools if bp.pool.dex in TRACKED_EVENT_DEXES),
        key=lambda bp: bp.pool.liquidity_usd, reverse=True,
    )[:LIQUIDITY_EVENT_POOLS]
    event_lists = await asyncio.gather(*(_events(cg, bp.pool.address) for bp in tracked), return_exceptions=True)
    events_by_pool = {
        bp.pool.address: (None if isinstance(ev, BaseException) else ev) for bp, ev in zip(tracked, event_lists)
    }
    report = risk.assess(
        info=info, holders=holders, wallet=wallet,
        exit_liquidity_usd=pos.exit_liquidity_usd if pos else 0.0,
        has_market_price=price is not None,
        events_by_pool=events_by_pool,
        tracked_liquidity_usd=sum(bp.pool.liquidity_usd for bp in tracked),
        now=now,
    )
    flags = [Flag(code=f.code, severity=f.severity, title=f.title, detail=f.detail, links=list(f.links))
             for f in report.flags]

    if pos is None:
        return Holding(
            **base, status="no_route",
            status_detail="No pool on Solana can buy this token from you for SOL or stablecoins.",
            receive_usd=0.0, receive_low_usd=0.0, receive_high_usd=0.0,
            loss_usd=paper, loss_pct=100.0 if paper else 0.0, flags=flags, checks=report.checks,
        )

    full = pos.sells[-1]
    quote = await jup.sell_quote_usd(mint, balance, int(b.get("decimals") or 0))
    diff = (full.receive_usd / quote - 1) * 100 if quote else None
    jupiter = JupiterCheck(
        quote_usd=quote, model_usd=full.receive_usd, diff_pct=diff,
        flagged=diff is None or abs(diff) > JUPITER_FLAG_DIFF_PCT,
    )
    # Paper value uses the wallet endpoint's price, which is the market price the
    # pools were re-centred on, so paper and receive are on the same footing.
    return Holding(
        **base, status="analysed",
        receive_usd=full.receive_usd, receive_low_usd=full.receive_low_usd, receive_high_usd=full.receive_high_usd,
        loss_usd=paper - full.receive_usd,
        loss_pct=(1 - full.receive_usd / paper) * 100 if paper else 0.0,
        exit=pos, jupiter=jupiter, flags=flags, checks=report.checks,
    )


async def build_report(cg: CoinGeckoClient, jup: JupiterClient, wallet: str) -> PortfolioReport:
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    bal = await cg.wallet_balances(wallet)
    balances = [b for b in bal.get("balances", []) if b.get("network", "solana") == "solana"]

    priced = [b for b in balances if (_f(b.get("value_usd")) or 0.0) >= DUST_USD]
    cash = [b for b in priced if b["address"] in CASH_MINTS]
    tokens = [b for b in priced if b["address"] not in CASH_MINTS][:MAX_ANALYSED_TOKENS]
    chosen = {b["address"] for b in cash + tokens}
    skipped = [b for b in balances if b["address"] not in chosen]
    # The wallet endpoint returns one page sorted by value; holdings past it are dust.
    total_holdings = int(bal.get("total_holdings") or len(balances))

    holdings = await asyncio.gather(*(analyse_holding(cg, jup, b, wallet, now) for b in cash + tokens))
    holdings = sorted(holdings, key=lambda h: h.paper_usd, reverse=True)

    counted = [h for h in holdings if h.status != "error"]
    paper = sum(h.paper_usd for h in counted)
    receive = sum(h.receive_usd for h in counted)
    worst = sorted(
        (h for h in counted if h.status in ("analysed", "no_route") and h.loss_pct >= HOLDING_YOU_MIN_LOSS_PCT),
        key=lambda h: h.loss_usd, reverse=True,
    )
    return PortfolioReport(
        wallet=wallet,
        paper_usd=paper,
        receive_usd=receive,
        receive_low_usd=sum(h.receive_low_usd for h in counted),
        receive_high_usd=sum(h.receive_high_usd for h in counted),
        loss_usd=paper - receive,
        loss_pct=(1 - receive / paper) * 100 if paper else 0.0,
        holding_you=[h.mint for h in worst[:HOLDING_YOU_MAX]],
        holdings=holdings,
        skipped_count=len(skipped) + max(0, total_holdings - len(balances)),
        skipped_usd=sum(_f(b.get("value_usd")) or 0.0 for b in skipped),
        meta=ReportMeta(
            generated_at=now.isoformat(timespec="seconds"),
            duration_ms=int((time.monotonic() - started) * 1000),
            coingecko_calls=cg.calls,
            coingecko_cache_hits=cg.cache_hits,
            jupiter_calls=jup.calls,
        ),
    )
