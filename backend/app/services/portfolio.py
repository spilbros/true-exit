"""Portfolio Exit Report: for every token in a wallet, what selling it really returns."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.core.confidence import BAND_LOW
from app.core.pools import NATIVE_SOL, SOL, USDC, USDT
from app.core.position import PLAN_MIN_SAVING_USD, analyse_position
from app.core.confidence import reconcile_with_jupiter
from app.schemas import Holding, JupiterCheck, PositionExit, PortfolioReport, ReportMeta, range_position
from app.core import risk
from app.services.token import JUPITER_FLAG_DIFF_PCT, JUPITER_NOT_TRADABLE, SOLSCAN_TOKEN, load_context

JUPITER_NO_ROUTES = "NO_ROUTES_FOUND"
PROBE_USD = 10.0  # when the whole position has no route, ask Jupiter about this much

log = logging.getLogger(__name__)

MAX_ANALYSED_TOKENS = 20  # by value; the rest are counted as skipped
DUST_USD = 1.0
HOLDING_YOU_MIN_LOSS_PCT = 2.0
HOLDING_YOU_MAX = 3
# Only stablecoins count at face value. SOL moves and has an exit cost like any token.
WALLET_CASH = frozenset({USDC, USDT})
# A token whose pools hold less than this can't back a meaningful paper value:
# typically airdropped spam with a nominal price.
SPAM_LIQUIDITY_USD = 1_000.0


def spam_reason(h: Holding, exit_liquidity_usd: float | None) -> str | None:
    """Why a holding is likely spam, or None. Spam is left out of the wallet totals."""
    if h.status in ("cash", "error"):
        return None
    if h.checks.get("honeypot") == "flagged":
        return "CoinGecko flags it as a honeypot."
    if h.status == "jupiter_only":
        return None  # Jupiter pays for it, so it is real enough
    if exit_liquidity_usd is not None and exit_liquidity_usd < SPAM_LIQUIDITY_USD:
        return (f"Its pools hold ${exit_liquidity_usd:,.0f} in total, so the paper value has nothing behind it."
                if exit_liquidity_usd > 0 else "No pool holds any liquidity for it.")
    return None


def merge_native_sol(balances: list[dict]) -> list[dict]:
    """Native SOL and wrapped SOL are the same asset: one holding under the wSOL mint."""
    sol = [b for b in balances if b["address"] in (NATIVE_SOL, SOL)]
    if not sol:
        return balances
    rest = [b for b in balances if b["address"] not in (NATIVE_SOL, SOL)]
    merged = dict(sol[0], address=SOL, symbol="SOL", name="Solana",
                  balance=sum(float(b.get("balance") or 0) for b in sol),
                  value_usd=sum(_f(b.get("value_usd")) or 0.0 for b in sol))
    return sorted([*rest, merged], key=lambda b: _f(b.get("value_usd")) or 0.0, reverse=True)


def _f(v: object) -> float | None:
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


async def analyse_holding(
    cg: CoinGeckoClient, jup: JupiterClient, b: dict, wallet: str | None, now: datetime,
    rpc: SolanaRPC | None = None,
) -> Holding:
    liquidity: list[float] = []  # set once pool data is loaded
    h = await _analyse_holding(cg, jup, b, wallet, now, rpc, liquidity)
    reason = spam_reason(h, liquidity[0] if liquidity else None)
    return h.model_copy(update={"likely_spam": True, "spam_reason": reason}) if reason else h


async def _analyse_holding(
    cg: CoinGeckoClient, jup: JupiterClient, b: dict, wallet: str | None, now: datetime,
    rpc: SolanaRPC | None, liquidity: list[float],
) -> Holding:
    mint, balance = b["address"], float(b["balance"])
    price = _f(b.get("price_usd"))
    paper = _f(b.get("value_usd")) or 0.0
    decimals = int(b.get("decimals") or 0)
    base = dict(
        mint=mint, symbol=b.get("symbol") or "?", name=b.get("name") or "", balance=balance,
        price_usd=price, paper_usd=paper, solscan_url=SOLSCAN_TOKEN + mint,
    )
    if mint in WALLET_CASH:
        return Holding(
            **base, status="cash", status_detail="Stablecoins are counted at face value.",
            receive_usd=paper, receive_low_usd=paper, receive_high_usd=paper, loss_usd=0.0, loss_pct=0.0,
        )
    # The wallet endpoint's price can lag the token endpoint's by a few percent
    # (seen +2.9%); the exit model and its error bands are calibrated on the latter.
    try:
        fresh = _f((await cg.token(mint)).get("price_usd"))
    except Exception:  # keep the wallet price if the token lookup fails
        fresh = None
    if fresh:
        price, paper = fresh, balance * fresh
        base.update(price_usd=price, paper_usd=paper)
    try:
        ctx, (quote, quote_error) = await asyncio.gather(
            load_context(cg, mint, price, wallet, now, rpc), jup.sell_quote(mint, balance, decimals)
        )
    except Exception as e:  # one broken token must not sink the whole report
        log.warning("token %s failed: %r", mint, e)
        return Holding(
            **base, status="error", status_detail="Could not load pool data from CoinGecko.",
            receive_usd=0.0, receive_low_usd=0.0, receive_high_usd=0.0, loss_usd=0.0, loss_pct=0.0,
        )
    liquidity.append(ctx.exit_liquidity_usd)
    if ctx.liquidity.price_source == "onchain" and ctx.liquidity.pools:
        # The live pools' price, not CoinGecko's (which can trail by a few percent):
        # "on paper" and "you'd get" then rest on the same price.
        price = ctx.liquidity.pools[0].spot_price_usd
        paper = balance * price
        base.update(price_usd=price, paper_usd=paper, price_source="onchain")
    pos = analyse_position(
        ctx.liquidity.pools, balance, has_market_price=price is not None, volume_24h_usd=ctx.liquidity.volume_24h_usd
    )
    flags, report = ctx.flags, ctx.risk
    unsellable = dict(receive_usd=0.0, receive_low_usd=0.0, receive_high_usd=0.0,
                      loss_usd=paper, loss_pct=100.0 if paper else 0.0, flags=flags, checks=report.checks)

    if quote_error == JUPITER_NOT_TRADABLE:
        # Jupiter blocks some tokens outright (its own lists; nothing on-chain shows it).
        # Pools may exist, but the standard way to sell is closed, so we count nothing.
        pools_note = (
            f" Its pools would pay about ${pos.sells[-1].receive_usd:,.0f} if you can trade with them directly."
            if pos else ""
        )
        return Holding(
            **base, status="not_tradable",
            status_detail="Jupiter, Solana's main swap router, refuses to trade this token." + pools_note,
            jupiter=JupiterCheck(quote_usd=None, model_usd=pos.sells[-1].receive_usd if pos else 0.0,
                                 diff_pct=None, flagged=True),
            **unsellable,
        )

    full_unrouted = False
    if quote is None and quote_error == JUPITER_NO_ROUTES and pos is not None and paper > 0:
        # No route for the whole position. A small probe tells a size problem (the
        # position is bigger than what Jupiter can fill) from a token Jupiter won't
        # route at all, e.g. a copycat stablecoin whose "pool" nobody trades against.
        small, _ = await jup.sell_quote(mint, balance * min(1.0, PROBE_USD / paper), decimals)
        if not small:
            return Holding(
                **base, status="no_route",
                status_detail=(
                    "Jupiter, Solana's main swap router, finds no route to sell this token at any size, "
                    f"not even ${PROBE_USD:.0f}. Its pools would pay about ${pos.sells[-1].receive_usd:,.0f} "
                    "if you can trade with them directly, but nothing confirms that."
                ),
                jupiter=JupiterCheck(quote_usd=None, model_usd=pos.sells[-1].receive_usd, diff_pct=None, flagged=True),
                **unsellable,
            )
        full_unrouted = True

    if pos is not None and pos.sells[-1].receive_usd <= 0 and quote and quote > 0:
        pos = None  # our pools pay nothing (e.g. all dropped as dead), yet Jupiter routes it
    if pos is None:
        # No pool we model can buy it, but Jupiter may still route it. Never call a
        # position unsellable when it isn't.
        if quote and quote > 0:
            return Holding(
                **base, status="jupiter_only",
                status_detail=(
                    "None of the pools we model can buy this token, but Jupiter found a route "
                    "(usually through another token). The figure is Jupiter's live quote; "
                    "we can't estimate a smaller sale or a range."
                ),
                receive_usd=quote,
                receive_low_usd=quote * (1 + BAND_LOW[0]),
                receive_high_usd=min(quote * (1 + BAND_LOW[1]), max(paper, quote)),
                loss_usd=paper - quote, loss_pct=(1 - quote / paper) * 100 if paper else 0.0,
                jupiter=JupiterCheck(quote_usd=quote, model_usd=0.0, diff_pct=None, flagged=True),
                flags=flags, checks=report.checks,
            )
        return Holding(
            **base, status="no_route",
            status_detail="No pool on Solana can buy this token from you for SOL or stablecoins.",
            **unsellable,
        )

    full = pos.sells[-1]
    diff = (full.receive_usd / quote - 1) * 100 if quote else None
    jupiter = JupiterCheck(
        quote_usd=quote, model_usd=full.receive_usd, diff_pct=diff,
        flagged=diff is None or abs(diff) > JUPITER_FLAG_DIFF_PCT,
        vs_range=range_position(quote, full.receive_low_usd, full.receive_high_usd),
    )
    r = reconcile_with_jupiter(full.receive_usd, full.receive_low_usd, full.receive_high_usd, pos.confidence, quote)
    if r.reason:
        pos = pos.model_copy(update={"confidence": r.confidence,
                                     "confidence_reasons": [*pos.confidence_reasons, r.reason]})
    if r.estimate != full.receive_usd:
        pos = follow_jupiter_headline(pos, r.estimate, r.low, r.high)
    if full_unrouted:
        pos = pos.model_copy(update={"confidence": "low", "confidence_reasons": [
            *pos.confidence_reasons,
            "Jupiter finds no route for the whole position, only for smaller amounts, so the full-exit figure is unconfirmed.",
        ]})
    if paper:  # after any Jupiter adjustment, so the flag quotes the same figure as the headline
        risk.exit_cost_flags((1 - r.estimate / paper) * 100, "Selling your whole position", report)
        flags = ctx.flags
    # Paper value uses the same price the pools were re-centred on, so paper and
    # receive are on the same footing.
    return Holding(
        **base, status="analysed",
        receive_usd=r.estimate, receive_low_usd=r.low, receive_high_usd=r.high,
        loss_usd=paper - r.estimate,
        loss_pct=(1 - r.estimate / paper) * 100 if paper else 0.0,
        exit=pos, jupiter=jupiter, flags=flags, checks=report.checks,
    )


def follow_jupiter_headline(pos: PositionExit, estimate: float, low: float, high: float) -> PositionExit:
    """The headline moved to Jupiter's quote: make the full-sell row and the exit plan's
    "selling it all now" agree with it, and mark the rest (smaller sells, curve, limits) as model-only."""
    paper = pos.paper_usd
    last = pos.sells[-1].model_copy(update={
        "receive_usd": estimate, "receive_low_usd": low, "receive_high_usd": high,
        "loss_pct": (1 - estimate / paper) * 100 if paper else 0.0,
    })
    now_loss = paper - estimate
    plans = [
        p.model_copy(update={"now_loss_usd": now_loss})
        for p in pos.plans
        if now_loss - p.loss_usd >= PLAN_MIN_SAVING_USD
    ]
    return pos.model_copy(update={
        "sells": [*pos.sells[:-1], last],
        "plans": plans,
        "plan": next((p for p in plans if pos.plan and p.budget_pct == pos.plan.budget_pct), None),
        "jupiter_adjusted": True,
    })


async def build_report(
    cg: CoinGeckoClient, jup: JupiterClient, wallet: str, rpc: SolanaRPC | None = None
) -> PortfolioReport:
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    bal = await cg.wallet_balances(wallet)
    raw = [b for b in bal.get("balances", []) if b.get("network", "solana") == "solana"]
    balances = merge_native_sol(raw)

    priced = [b for b in balances if (_f(b.get("value_usd")) or 0.0) >= DUST_USD]
    cash = [b for b in priced if b["address"] in WALLET_CASH]
    tokens = [b for b in priced if b["address"] not in WALLET_CASH][:MAX_ANALYSED_TOKENS]
    chosen = {b["address"] for b in cash + tokens}
    skipped = [b for b in balances if b["address"] not in chosen]
    # The wallet endpoint returns one page sorted by value; holdings past it are dust.
    total_holdings = int(bal.get("total_holdings") or len(raw))

    holdings = await asyncio.gather(*(analyse_holding(cg, jup, b, wallet, now, rpc) for b in cash + tokens))
    holdings = sorted(holdings, key=lambda h: (h.likely_spam, -h.paper_usd))

    spam = [h for h in holdings if h.likely_spam]
    counted = [h for h in holdings if h.status != "error" and not h.likely_spam]
    paper = sum(h.paper_usd for h in counted)
    receive = sum(h.receive_usd for h in counted)
    worst = sorted(
        (h for h in counted if h.status in ("analysed", "jupiter_only", "not_tradable", "no_route") and h.loss_pct >= HOLDING_YOU_MIN_LOSS_PCT),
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
        skipped_count=len(skipped) + max(0, total_holdings - len(raw)),
        skipped_usd=sum(_f(b.get("value_usd")) or 0.0 for b in skipped),
        spam_count=len(spam),
        spam_usd=sum(h.paper_usd for h in spam),
        meta=ReportMeta(
            generated_at=now.isoformat(timespec="seconds"),
            duration_ms=int((time.monotonic() - started) * 1000),
            coingecko_calls=cg.calls,
            coingecko_cache_hits=cg.cache_hits,
            jupiter_calls=jup.calls,
        ),
    )
