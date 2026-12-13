"""Per-token analysis shared by the portfolio report, the pre-trade check and quotes."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from app.clients.coingecko import CoinGeckoClient, NotTracked
from app.clients.jupiter import USDC_DECIMALS, JupiterClient, settle_mint
from app.clients.solana_rpc import SolanaRPC
from app.core import confidence, risk
from app.core.pools import EXCLUDED_DEXES, QUOTE_MINTS
from app.core.exit_model import loss_pct, optimal_split
from app.core.position import pool_views
from app.core.stress import biggest_pool_pulled
from app.core.trade import analyse_trade
from app.schemas import (
    ExitableCap,
    Flag,
    JupiterCheck,
    JupiterRoundTrip,
    JupiterOnly,
    MaxSell,
    Verification,
    VerifyRow,
    range_position,
    ReportMeta,
    Resolved,
    SellQuote,
    TokenSummary,
    TradeCheckReport,
)
from app.services.liquidity import TokenLiquidity, load_token_liquidity

log = logging.getLogger(__name__)

JUPITER_FLAG_DIFF_PCT = 20.0
JUPITER_NOT_TRADABLE = "TOKEN_NOT_TRADABLE"  # Jupiter's errorCode for tokens it blocks
LIQUIDITY_EVENT_POOLS = 3  # largest tracked (pumpswap) pools checked per token
TRACKED_EVENT_DEXES = frozenset({"pumpswap"})  # Solana DEXes CoinGecko has liquidity events for
SOLSCAN_TOKEN = "https://solscan.io/token/"
GECKOTERMINAL_TOKEN = "https://www.geckoterminal.com/solana/tokens/"


class TokenNotFound(Exception):
    pass


@dataclass(frozen=True)
class TokenContext:
    liquidity: TokenLiquidity
    risk: risk.RiskReport

    @property
    def flags(self) -> list[Flag]:
        return [
            Flag(code=f.code, severity=f.severity, title=f.title, detail=f.detail, links=list(f.links))
            for f in self.risk.flags
        ]

    @property
    def exit_liquidity_usd(self) -> float:
        return sum(b.pool.liquidity_usd for b in self.liquidity.pools)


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


async def load_context(
    cg: CoinGeckoClient, mint: str, price_usd: float | None, wallet: str | None, now: datetime,
    rpc: SolanaRPC | None = None,
) -> TokenContext:
    """Pools and risk flags for a token. Raises if pool data cannot be loaded;
    missing risk data only marks the affected checks unavailable."""
    liq, info, holders = await asyncio.gather(
        load_token_liquidity(cg, mint, price_usd, rpc),
        cg.token_info(mint),
        cg.top_holders(mint),
        return_exceptions=True,
    )
    if isinstance(liq, BaseException):
        raise liq
    tracked = sorted(
        (bp for bp in liq.pools if bp.pool.dex in TRACKED_EVENT_DEXES),
        key=lambda bp: bp.pool.liquidity_usd, reverse=True,
    )[:LIQUIDITY_EVENT_POOLS]
    event_lists = await asyncio.gather(*(_events(cg, bp.pool.address) for bp in tracked), return_exceptions=True)
    report = risk.assess(
        info=None if isinstance(info, BaseException) else info,
        holders=None if isinstance(holders, BaseException) else holders,
        wallet=wallet,
        exit_liquidity_usd=sum(b.pool.liquidity_usd for b in liq.pools),
        has_market_price=price_usd is not None,
        events_by_pool={
            bp.pool.address: (None if isinstance(ev, BaseException) else ev) for bp, ev in zip(tracked, event_lists)
        },
        tracked_liquidity_usd=sum(bp.pool.liquidity_usd for bp in tracked),
        now=now,
        transfer_fee_bps=liq.transfer_fee.bps if liq.transfer_fee else None,
        transfer_fee_adjustable=bool(liq.transfer_fee and liq.transfer_fee.adjustable),
        mint=mint,
    )
    return TokenContext(liq, report)


async def token_attrs(cg: CoinGeckoClient, mint: str) -> dict:
    try:
        return await cg.token(mint)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise TokenNotFound(mint) from e
        raise


def _meta(cg: CoinGeckoClient, jup: JupiterClient, started: float, now: datetime) -> ReportMeta:
    return ReportMeta(
        generated_at=now.isoformat(timespec="seconds"),
        duration_ms=int((time.monotonic() - started) * 1000),
        coingecko_calls=cg.calls,
        coingecko_cache_hits=cg.cache_hits,
        jupiter_calls=jup.calls,
    )


async def resolve(cg: CoinGeckoClient, address: str, rpc: SolanaRPC | None = None, **_: object) -> Resolved:
    """Is the address a token CoinGecko knows, a pool (resolved to its token), a program,
    or (otherwise) a wallet?"""
    try:
        t = await token_attrs(cg, address)
    except TokenNotFound:
        pool = next(iter(await cg.pools_multi([address])), None)
        if pool is not None:
            mint = pool_token(pool)
            return Resolved(address=mint, kind="token", symbol=(await token_attrs(cg, mint)).get("symbol"), pool=address)
        if rpc is not None and await rpc.is_program(address):
            return Resolved(address=address, kind="program")
        return Resolved(address=address, kind="wallet")
    return Resolved(address=address, kind="token", symbol=t.get("symbol"))


def pool_token(pool: dict) -> str:
    """The token a pool trades: the side that isn't SOL/USDC/USDT, else the base token."""
    rel = pool["relationships"]
    base, quote = (rel[s]["data"]["id"].removeprefix("solana_") for s in ("base_token", "quote_token"))
    return quote if base in QUOTE_MINTS and quote not in QUOTE_MINTS else base


def exit_leg(entry_loss_pct: float, round_trip_pct: float) -> float:
    """The exit loss that, after `entry_loss_pct` on the way in, adds up to `round_trip_pct`.
    Losses compound: (1 - rt) = (1 - entry) * (1 - exit)."""
    kept_in = 1 - entry_loss_pct / 100
    return (1 - (1 - round_trip_pct / 100) / kept_in) * 100 if kept_in > 0 else round_trip_pct


EXITABLE_LOSS_PCT = 5.0


def exitable_cap(attrs: dict, max_position: list[MaxSell]) -> ExitableCap | None:
    """CoinGecko's market cap (or FDV when there's no verified cap) next to the largest
    sell our curve says loses at most EXITABLE_LOSS_PCT. None without a cap or a curve."""
    cap, kind = _f(attrs.get("market_cap_usd")), "market cap"
    if not cap:
        cap, kind = _f(attrs.get("fdv_usd")), "FDV"
    limit = next((m for m in max_position if m.max_loss_pct == EXITABLE_LOSS_PCT), None)
    if not cap or cap <= 0 or limit is None:
        return None
    exitable = min(limit.sell_usd, cap)
    return ExitableCap(cap_usd=cap, cap_kind=kind, max_loss_pct=EXITABLE_LOSS_PCT,
                       exitable_usd=exitable, share=exitable / cap)


async def trade_check(
    cg: CoinGeckoClient, jup: JupiterClient, mint: str, usd: float, rpc: SolanaRPC | None = None
) -> TradeCheckReport:
    started, now = time.monotonic(), datetime.now(timezone.utc)
    t = await token_attrs(cg, mint)
    price = _f(t.get("price_usd"))
    decimals = int(t.get("decimals") or 0)
    ctx = await load_context(cg, mint, price, None, now, rpc)
    pools = ctx.liquidity.pools
    check = analyse_trade(pools, usd, has_market_price=price is not None, volume_24h_usd=ctx.liquidity.volume_24h_usd)

    jupiter = None
    views = []
    if check is not None:
        sell_split = optimal_split([b.pool for b in pools], check.tokens)
        check = check.model_copy(update={"liquidity_pull": biggest_pool_pulled(pools, check.tokens)})
        views = pool_views(pools, sell_split.amounts)
        jup_tokens = await jup.buy_quote_tokens(mint, usd, decimals)
        jup_back = await jup.sell_quote_usd(mint, jup_tokens, decimals) if jup_tokens else None
        diff = (check.sell_back_usd / jup_back - 1) * 100 if jup_back else None
        jupiter = JupiterRoundTrip(
            buy_tokens=jup_tokens,
            sell_usd=jup_back,
            round_trip_pct=loss_pct(usd, 1.0, jup_back) if jup_back else None,
            model_round_trip_pct=check.round_trip_pct,
            model_sell_usd=check.sell_back_usd,
            diff_pct=diff,
            flagged=diff is None or abs(diff) > JUPITER_FLAG_DIFF_PCT,
            vs_range=range_position(jup_back, check.sell_back_low_usd, check.sell_back_high_usd),
        )
        r = confidence.reconcile_with_jupiter(
            check.sell_back_usd, check.sell_back_low_usd, check.sell_back_high_usd, check.confidence, jup_back)
        if not r.reason:  # at most a silent widening to cover a rounding-size miss
            check = check.model_copy(update={"sell_back_low_usd": r.low, "sell_back_high_usd": r.high})
        else:
            round_trip = loss_pct(usd, 1.0, r.estimate)
            check = check.model_copy(update={
                "sell_back_usd": r.estimate, "sell_back_low_usd": r.low, "sell_back_high_usd": r.high,
                "round_trip_pct": round_trip, "exit_loss_pct": exit_leg(check.entry_loss_pct, round_trip),
                "confidence": r.confidence, "confidence_reasons": [*check.confidence_reasons, r.reason],
                "jupiter_adjusted": r.estimate != check.sell_back_usd,
            })
        # After any Jupiter adjustment, so the flag quotes the same round trip as the headline.
        risk.exit_cost_flags(
            check.round_trip_pct, f"A ${usd:,.0f} round trip (buy now, sell later at today's price and liquidity)", ctx.risk
        )
    return TradeCheckReport(
        token=TokenSummary(
            mint=mint, symbol=t.get("symbol") or "?", name=t.get("name") or "", decimals=decimals,
            price_usd=pools[0].spot_price_usd if pools and ctx.liquidity.price_source == "onchain" else price,
            price_source=ctx.liquidity.price_source if pools else "coingecko",
            exit_liquidity_usd=ctx.exit_liquidity_usd,
            volume_24h_usd=ctx.liquidity.volume_24h_usd,
            solscan_url=SOLSCAN_TOKEN + mint, geckoterminal_url=GECKOTERMINAL_TOKEN + mint,
        ),
        check=check, jupiter=jupiter, pools=views, flags=ctx.flags, checks=ctx.risk.checks,
        exitable=exitable_cap(t, check.max_position) if check else None,
        jupiter_only=await _jupiter_only(cg, jup, mint, usd, decimals) if check is None else None,
        meta=_meta(cg, jup, started, now),
    )


async def _jupiter_only(cg: CoinGeckoClient, jup: JupiterClient, mint: str, usd: float, decimals: int) -> JupiterOnly:
    """No pool we model: is the token still on a launchpad curve, and what does Jupiter say?"""
    try:
        listing = await cg.token_pools(mint)  # cached: load_context just fetched it
    except Exception:  # noqa: BLE001 - the label is a nicety; the quote below still answers
        listing = []
    curve = any(p["relationships"]["dex"]["data"]["id"] in EXCLUDED_DEXES for p in listing)
    tokens = await jup.buy_quote_tokens(mint, usd, decimals)
    back = await jup.sell_quote_usd(mint, tokens, decimals) if tokens else None
    return JupiterOnly(on_bonding_curve=curve, usd=usd, buy_tokens=tokens, sell_usd=back,
                       round_trip_pct=loss_pct(usd, 1.0, back) if back else None)


VERIFY_SIZES_USD = (100, 1_000, 5_000, 20_000)


async def verify(
    cg: CoinGeckoClient, jup: JupiterClient, mint: str, rpc: SolanaRPC | None = None
) -> Verification | None:
    """The accuracy check, live, for one token: sell several sizes through the pool model
    and ask Jupiter for the same token amounts, the way scripts/accuracy.py does."""
    started, now = time.monotonic(), datetime.now(timezone.utc)
    t = await token_attrs(cg, mint)
    price = _f(t.get("price_usd"))
    decimals = int(t.get("decimals") or 0)
    # Pools read fresh, not from the 15-second cache: Jupiter quotes right after.
    liq = await load_token_liquidity(cg, mint, price, rpc.uncached() if rpc else None)
    if not liq.pools:
        return None
    ref = price or liq.pools[0].spot_price_usd
    pools = [b.pool for b in liq.pools]

    async def row(usd: float) -> VerifyRow:
        amount = usd / ref
        split = optimal_split(pools, amount)
        a = confidence.assess(liq.pools, split.amounts, split.output_usd, usd,
                              has_market_price=price is not None, volume_24h_usd=liq.volume_24h_usd)
        body, _ = await jup.quote(mint, settle_mint(mint), int(amount * 10**decimals))
        quote = int(body["outAmount"]) / 10**USDC_DECIMALS if body else None
        route = sorted({(s.get("swapInfo") or {}).get("label", "?") for s in (body or {}).get("routePlan") or []})
        return VerifyRow(
            size_usd=usd, tokens=amount, model_usd=split.output_usd, low_usd=a.low_usd, high_usd=a.high_usd,
            confidence=a.confidence, jupiter_usd=quote, jupiter_route=route,
            error_pct=(split.output_usd / quote - 1) * 100 if quote else None,
            in_range=a.low_usd <= quote <= a.high_usd if quote else None,
        )

    rows = list(await asyncio.gather(*(row(u) for u in VERIFY_SIZES_USD)))
    return Verification(mint=mint, symbol=t.get("symbol") or "?", price_usd=ref,
                        checked_at=now.isoformat(timespec="seconds"), rows=rows, meta=_meta(cg, jup, started, now))


async def sell_quote(
    cg: CoinGeckoClient, jup: JupiterClient, mint: str, amount: float, rpc: SolanaRPC | None = None
) -> SellQuote | None:
    """Model estimate and Jupiter quote for selling `amount` tokens (the sell-size slider)."""
    started, now = time.monotonic(), datetime.now(timezone.utc)
    t = await token_attrs(cg, mint)
    price = _f(t.get("price_usd"))
    liq = await load_token_liquidity(cg, mint, price, rpc)
    if not liq.pools or amount <= 0:
        return None
    ref = liq.pools[0].spot_price_usd
    split = optimal_split([b.pool for b in liq.pools], amount)
    a = confidence.assess(
        liq.pools, split.amounts, split.output_usd, amount * ref,
        has_market_price=price is not None, volume_24h_usd=liq.volume_24h_usd,
    )
    quote = await jup.sell_quote_usd(mint, amount, int(t.get("decimals") or 0))
    diff = (split.output_usd / quote - 1) * 100 if quote else None
    r = confidence.reconcile_with_jupiter(split.output_usd, a.low_usd, a.high_usd, a.confidence, quote)
    return SellQuote(
        mint=mint, amount=amount, paper_usd=amount * ref, receive_usd=r.estimate,
        receive_low_usd=r.low, receive_high_usd=r.high,
        loss_pct=loss_pct(amount, ref, r.estimate), confidence=r.confidence,
        jupiter=JupiterCheck(
            quote_usd=quote, model_usd=split.output_usd, diff_pct=diff,
            flagged=diff is None or abs(diff) > JUPITER_FLAG_DIFF_PCT,
            vs_range=range_position(quote, a.low_usd, a.high_usd),
        ),
        meta=_meta(cg, jup, started, now),
    )

