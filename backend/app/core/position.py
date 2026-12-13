"""Exit analysis of one position: what selling 25/50/100% returns, the exit curve
and the largest sell within a loss budget. Pure functions, no I/O."""

from __future__ import annotations

import math

from app.core import confidence
from app.core.exit_model import loss_pct, max_amount_within_loss, optimal_split, pool_output_usd
from app.core.pools import BuiltPool
from app.core.stress import biggest_pool_pulled
from app.schemas import CurvePoint, ExitPlan, MaxSell, PoolView, PositionExit, SellOutcome

SELL_FRACTIONS = (0.25, 0.5, 1.0)
LOSS_BUDGETS_PCT = (1.0, 3.0, 5.0)
CURVE_POINTS = 16
CURVE_MIN_USD = 10.0
GECKOTERMINAL_POOL = "https://www.geckoterminal.com/solana/pools/"
PLAN_BUDGET_PCT = 3.0
PLAN_VOLUME_SHARE = 0.10  # sell at most this share of the token's 24h volume per day
PLAN_MIN_SAVING_USD = 10.0  # below this the plan is not worth a card
PLAN_MAX_SELLS = 1000


def curve_sizes_usd(position_usd: float, points: int = CURVE_POINTS) -> list[float]:
    """Log-spaced sell sizes from ~$10 up to the whole position (at least $100)."""
    top = max(position_usd, 100.0)
    bottom = min(CURVE_MIN_USD, top / 10)
    step = (math.log(top) - math.log(bottom)) / (points - 1)
    return [math.exp(math.log(bottom) + i * step) for i in range(points)]


def pool_views(built: list[BuiltPool], amounts: tuple[float, ...]) -> list[PoolView]:
    """Pools behind an exit, largest first, with the share of USD each returns for `amounts`."""
    outs = [pool_output_usd(b.pool, a) for b, a in zip(built, amounts)]
    total_out = sum(outs) or 1.0
    return sorted(
        (
            PoolView(
                address=b.pool.address, dex=b.pool.dex, liquidity_usd=b.pool.liquidity_usd,
                fee_pct=b.pool.fee * 100, fee_source=b.fee_source,
                model="concentrated (approximated)" if b.pool.concentrated else "constant-product",
                two_hop=b.two_hop, share_of_exit=o / total_out, url=GECKOTERMINAL_POOL + b.pool.address,
                locked_pct=b.locked_pct,
            )
            for b, o in zip(built, outs)
        ),
        key=lambda v: v.liquidity_usd,
        reverse=True,
    )


def analyse_position(
    built: list[BuiltPool],
    balance: float,
    *,
    has_market_price: bool,
    volume_24h_usd: float | None,
) -> PositionExit | None:
    """Exit analysis for `balance` tokens, or None if no pool can take the sell.

    `built` are reconciled pools (see pools.reconcile_prices): all share one spot
    price, the market price, which is what "on paper" means here.
    """
    if not built or balance <= 0:
        return None
    price = built[0].spot_price_usd
    pools = [b.pool for b in built]
    if price <= 0:
        return None
    paper = balance * price

    sells: list[SellOutcome] = []
    full_split = None
    for frac in SELL_FRACTIONS:
        amount = balance * frac
        split = optimal_split(pools, amount)
        a = confidence.assess(
            built, split.amounts, split.output_usd, amount * price,
            has_market_price=has_market_price, volume_24h_usd=volume_24h_usd,
        )
        sells.append(SellOutcome(
            fraction=frac, amount=amount, paper_usd=amount * price, receive_usd=split.output_usd,
            receive_low_usd=a.low_usd, receive_high_usd=a.high_usd,
            loss_pct=loss_pct(amount, price, split.output_usd),
        ))
        if frac == 1.0:
            full_split, full_assessment = split, a

    curve = []
    for usd in curve_sizes_usd(paper):
        out = optimal_split(pools, usd / price).output_usd
        curve.append(CurvePoint(sell_usd=usd, receive_usd=out, loss_pct=loss_pct(usd / price, price, out)))

    max_sell = []
    for budget in LOSS_BUDGETS_PCT:
        usd = max_amount_within_loss(pools, price, budget) * price
        max_sell.append(MaxSell(max_loss_pct=budget, sell_usd=usd, share_of_position=usd / paper if paper else None))

    assert full_split is not None
    views = pool_views(built, full_split.amounts)
    plans = [
        plan
        for m in max_sell
        if (plan := exit_plan(pools, price, paper, m.sell_usd, sells[-1].receive_usd, volume_24h_usd, m.max_loss_pct))
    ]
    return PositionExit(
        price_usd=price, paper_usd=paper, sells=sells, curve=curve, max_sell=max_sell,
        confidence=full_assessment.confidence, confidence_reasons=list(full_assessment.reasons),
        pools=views, exit_liquidity_usd=sum(p.liquidity_usd for p in pools),
        plan=next((x for x in plans if x.budget_pct == PLAN_BUDGET_PCT), None),
        plans=plans,
        liquidity_pull=biggest_pool_pulled(built, balance),
    )


def exit_plan(
    pools, price: float, paper: float, chunk_usd: float, now_receive_usd: float, volume_24h_usd: float | None,
    budget_pct: float = PLAN_BUDGET_PCT,
) -> ExitPlan | None:
    """Sell `paper` in pieces of `chunk_usd` (the largest sell within `budget_pct`), or None
    when one sell already fits the budget, no piece fits it, or splitting saves nothing."""
    if chunk_usd <= 0 or chunk_usd >= paper * 0.999:
        return None
    full, rest = divmod(paper, chunk_usd)
    n = int(full) + (1 if rest > chunk_usd * 1e-6 else 0)
    if n > PLAN_MAX_SELLS:
        return None
    receive = full * optimal_split(pools, chunk_usd / price).output_usd
    if rest > chunk_usd * 1e-6:
        receive += optimal_split(pools, rest / price).output_usd
    now_loss, loss = paper - now_receive_usd, paper - receive
    if now_loss - loss < PLAN_MIN_SAVING_USD:
        return None
    daily = days = None
    if volume_24h_usd and volume_24h_usd > 0:
        daily = PLAN_VOLUME_SHARE * volume_24h_usd
        days = max(1, math.ceil(paper / daily))
    return ExitPlan(
        budget_pct=budget_pct, chunk_usd=chunk_usd, sells=n, receive_usd=receive, loss_usd=loss,
        now_loss_usd=now_loss, volume_24h_usd=volume_24h_usd, daily_usd=daily, days=days,
    )
