"""API response models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

Confidence = Literal["high", "medium", "low"]


class SellOutcome(BaseModel):
    fraction: float  # share of the position sold, 0..1
    amount: float  # tokens
    paper_usd: float  # amount * market price
    receive_usd: float  # model estimate
    receive_low_usd: float
    receive_high_usd: float
    loss_pct: float


class CurvePoint(BaseModel):
    sell_usd: float  # on-screen value of the tokens sold
    receive_usd: float
    loss_pct: float


class MaxSell(BaseModel):
    max_loss_pct: float
    sell_usd: float  # on-screen value you can sell within that loss
    share_of_position: float | None  # sell_usd / position value


class PoolView(BaseModel):
    address: str
    dex: str
    liquidity_usd: float
    fee_pct: float
    fee_source: str
    model: Literal["constant-product", "concentrated (approximated)"]
    two_hop: bool
    share_of_exit: float  # share of the 100% sell routed here, by USD returned
    url: str


class JupiterCheck(BaseModel):
    quote_usd: float | None  # None: Jupiter found no route
    model_usd: float
    diff_pct: float | None  # model / Jupiter - 1, in percent
    flagged: bool  # |diff| above the threshold, or no route


class Flag(BaseModel):
    code: str
    severity: Literal["high", "medium", "info"]
    title: str
    detail: str
    links: list[str] = []


class PositionExit(BaseModel):
    """Exit analysis for one position, pure model output."""

    price_usd: float
    paper_usd: float
    sells: list[SellOutcome]
    curve: list[CurvePoint]
    max_sell: list[MaxSell]
    confidence: Confidence
    confidence_reasons: list[str]
    pools: list[PoolView]
    exit_liquidity_usd: float


class Holding(BaseModel):
    mint: str
    symbol: str
    name: str
    balance: float
    price_usd: float | None
    paper_usd: float
    status: Literal["analysed", "cash", "no_route", "error"]
    status_detail: str | None = None
    receive_usd: float  # selling 100%
    receive_low_usd: float
    receive_high_usd: float
    loss_usd: float
    loss_pct: float
    exit: PositionExit | None = None
    jupiter: JupiterCheck | None = None
    flags: list[Flag] = []
    checks: dict[str, Literal["ok", "flagged", "unavailable"]] = {}
    solscan_url: str


class ReportMeta(BaseModel):
    generated_at: str
    duration_ms: int
    coingecko_calls: int
    coingecko_cache_hits: int
    jupiter_calls: int
    data_source: str = "CoinGecko API (onchain / GeckoTerminal data); quotes by Jupiter"


class PortfolioReport(BaseModel):
    wallet: str
    paper_usd: float
    receive_usd: float
    receive_low_usd: float
    receive_high_usd: float
    loss_usd: float
    loss_pct: float
    holding_you: list[str]  # mints whose exit costs the most, worst first
    holdings: list[Holding]
    skipped_count: int  # dust, unpriced or beyond the analysis limit
    skipped_usd: float
    meta: ReportMeta
