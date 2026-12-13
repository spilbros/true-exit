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
    locked_pct: float | None = None  # LP locked or burned, % (CoinGecko, updated daily); None: unknown


class LiquidityPull(BaseModel):
    """Stress scenario: the same sell if the pool with the most liquidity were pulled (pool model only)."""

    pool_address: str
    dex: str
    liquidity_usd: float
    share_of_liquidity: float  # of all the pools the sell can use
    locked_pct: float | None  # that pool's LP locked or burned, %; None: unknown
    only_pool: bool  # nothing left to sell into without it
    receive_usd: float  # the sell with every pool
    receive_without_usd: float  # the sell without the biggest pool
    drop_pct: float  # 1 - without / with, in percent


RangePosition = Literal["inside", "below", "above"]


def range_position(quote: float | None, low: float, high: float) -> RangePosition | None:
    """Jupiter's quote against our [low, high] range, or None without a quote."""
    if quote is None:
        return None
    return "below" if quote < low else "above" if quote > high else "inside"


class JupiterCheck(BaseModel):
    quote_usd: float | None  # None: Jupiter found no route
    model_usd: float
    diff_pct: float | None  # model / Jupiter - 1, in percent
    flagged: bool  # |diff| above the threshold, or no route
    # Where Jupiter's quote falls against our range: "below" means we promised too much.
    vs_range: RangePosition | None = None


class Flag(BaseModel):
    code: str
    severity: Literal["high", "medium", "info"]
    title: str
    detail: str
    links: list[str] = []


class ExitPlan(BaseModel):
    """Selling in pieces that each stay within a loss budget, paced by daily volume.
    Assumes arbitrage refills the pools between sells; nothing guarantees that."""

    budget_pct: float
    chunk_usd: float  # paper value of one sell
    sells: int
    receive_usd: float  # all sells added up, if pools recover between them
    loss_usd: float
    now_loss_usd: float  # selling everything at once, same model
    volume_24h_usd: float | None
    daily_usd: float | None  # pace: at most VOLUME_SHARE of a day's trading
    days: int | None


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
    plan: ExitPlan | None = None  # at PLAN_BUDGET_PCT (3%)
    plans: list[ExitPlan] = []  # one per loss budget that has a plan
    # The full-sell row and plans follow Jupiter's quote; smaller sells, curve and limits are model-only.
    jupiter_adjusted: bool = False
    liquidity_pull: LiquidityPull | None = None  # selling the whole position without the biggest pool


class Holding(BaseModel):
    mint: str
    symbol: str
    name: str
    balance: float
    price_usd: float | None
    paper_usd: float
    price_source: Literal["onchain", "coingecko"] = "coingecko"
    status: Literal["analysed", "jupiter_only", "not_tradable", "cash", "no_route", "error"]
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
    likely_spam: bool = False  # left out of the wallet totals
    spam_reason: str | None = None


class Source(BaseModel):
    """One upstream response a report was built from (see clients/sources.py)."""

    provider: Literal["coingecko", "jupiter", "solana_rpc"]
    endpoint: str  # template, e.g. "GET /api/v3/onchain/networks/solana/tokens/{address}/pools"
    label: str  # what it gives us, in plain words
    role: Literal["market", "risk", "balances", "quote", "trades", "other"]  # which numbers it feeds
    url: str | None  # the request, without credentials; None for RPC (the RPC URL can hold a key)
    check_url: str | None  # a public page with the same data, no key needed
    fetched_at: str | None  # when the provider answered (for a cached answer: when first fetched)
    cached: bool
    addresses: list[str]  # token / pool / wallet addresses involved (RPC: the first few accounts)
    count: int  # how many addresses in total


class ReportMeta(BaseModel):
    generated_at: str
    duration_ms: int
    coingecko_calls: int
    coingecko_cache_hits: int
    jupiter_calls: int
    data_source: str = "CoinGecko API (onchain / GeckoTerminal data); quotes by Jupiter"
    sources: list[Source] = []  # evidence trail, filled for every report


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
    spam_count: int = 0  # holdings marked likely_spam, not in paper/receive
    spam_usd: float = 0.0  # their paper value
    meta: ReportMeta


class RoundTripPoint(BaseModel):
    usd: float  # size of the buy
    entry_loss_pct: float
    exit_loss_pct: float
    round_trip_pct: float


class TradeCheck(BaseModel):
    usd: float  # spent on the buy
    tokens: float  # received
    value_usd: float  # tokens * market price
    entry_loss_pct: float
    sell_back_usd: float  # selling those tokens at today's liquidity
    sell_back_low_usd: float
    sell_back_high_usd: float
    exit_loss_pct: float
    round_trip_pct: float  # 1 - sell_back / usd
    confidence: Confidence
    confidence_reasons: list[str]
    max_buy: list[MaxSell]  # largest buy within an entry loss budget
    max_position: list[MaxSell]  # largest position you can exit within the budget
    max_safe: list[MaxSell] = []  # largest buy whose round trip (in and out) stays within the budget
    curve: list[RoundTripPoint]
    # The headline, range and exit leg were moved to Jupiter's quote; the size tables and curve stay pool-model only.
    jupiter_adjusted: bool = False
    liquidity_pull: LiquidityPull | None = None  # selling the bought tokens without the biggest pool


class JupiterRoundTrip(BaseModel):
    buy_tokens: float | None  # tokens Jupiter would give for the USDC
    sell_usd: float | None  # USDC Jupiter would give for those tokens
    round_trip_pct: float | None
    model_round_trip_pct: float
    model_sell_usd: float | None = None  # our pool model's sell-back, before any Jupiter adjustment
    diff_pct: float | None  # model sell-back / Jupiter sell-back - 1, in percent
    flagged: bool
    vs_range: RangePosition | None = None  # Jupiter's sell-back against our sell-back range


class TokenSummary(BaseModel):
    mint: str
    symbol: str
    name: str
    decimals: int
    price_usd: float | None
    price_source: Literal["onchain", "coingecko"] = "coingecko"
    exit_liquidity_usd: float
    volume_24h_usd: float | None
    solscan_url: str
    geckoterminal_url: str


class ExitableCap(BaseModel):
    """Market cap next to how much of it the pools could pay out today (CoinGecko cap, our curve)."""

    cap_usd: float
    cap_kind: Literal["market cap", "FDV"]  # FDV when CoinGecko has no verified market cap
    max_loss_pct: float  # the loss budget the exitable amount is measured at
    exitable_usd: float  # paper value of the largest sell within that loss
    share: float  # exitable / cap


class JupiterOnly(BaseModel):
    """A round trip quoted by Jupiter alone, for a token no pool we model can sell."""
    on_bonding_curve: bool  # still on a launchpad curve (pump.fun): no pool yet
    usd: float
    buy_tokens: float | None
    sell_usd: float | None
    round_trip_pct: float | None


class TradeCheckReport(BaseModel):
    token: TokenSummary
    check: TradeCheck | None  # None: no pool can sell you this token
    jupiter: JupiterRoundTrip | None
    jupiter_only: JupiterOnly | None = None  # set when check is None
    pools: list[PoolView]
    flags: list[Flag]
    checks: dict[str, Literal["ok", "flagged", "unavailable"]]
    meta: ReportMeta
    exitable: ExitableCap | None = None  # None: no market cap or FDV, or no pools


class SellQuote(BaseModel):
    mint: str
    amount: float
    paper_usd: float
    receive_usd: float
    receive_low_usd: float
    receive_high_usd: float
    loss_pct: float
    confidence: Confidence
    jupiter: JupiterCheck | None
    meta: ReportMeta


class VerifyRow(BaseModel):
    """One sell size: our raw pool model against Jupiter's quote for the same tokens."""
    size_usd: float  # at the reference price
    tokens: float
    model_usd: float  # the pool model before any Jupiter adjustment: what is being checked
    low_usd: float
    high_usd: float
    confidence: Confidence
    jupiter_usd: float | None
    jupiter_route: list[str]  # DEXes on Jupiter's route
    error_pct: float | None  # model / Jupiter - 1
    in_range: bool | None


class Verification(BaseModel):
    mint: str
    symbol: str
    price_usd: float
    checked_at: str
    rows: list[VerifyRow]
    meta: ReportMeta


class MaxSafeAnswer(BaseModel):
    """Public API: the largest buy you can still get back out of within a loss budget."""

    mint: str
    symbol: str
    budget_pct: float  # loss budget for the round trip (buy, then sell back), in percent
    max_safe_usd: float | None  # None: see `reason`
    reason: str | None = None
    round_trip_pct: float | None = None  # our figure at that size (Jupiter's when it is more cautious)
    jupiter_round_trip_pct: float | None = None  # Jupiter's live quotes, same round trip
    jupiter_vs_range: RangePosition | None = None
    # The size comes from our curve; the round trip above is re-checked at that size and takes
    # Jupiter's figure when it is more cautious, so it can land just over the budget.
    within_budget: bool | None = None
    confidence: Confidence | None = None
    report_url: str
    generated_at: str
    meta: ReportMeta


class Resolved(BaseModel):
    address: str  # for a pool: the token it trades
    kind: Literal["token", "wallet", "program"]
    symbol: str | None = None
    pool: str | None = None  # the pool address the user pasted (DexScreener, GeckoTerminal links)


class SearchHit(BaseModel):
    mint: str
    symbol: str
    name: str
    liquidity_usd: float
    volume_24h_usd: float
    pools: int
    liquidity_suspect: bool = False  # a pool's reported reserve no trading backs up (fake $1B "SOL")


class SearchResults(BaseModel):
    query: str
    hits: list[SearchHit]


class Example(BaseModel):
    wallet: str
    scenario: Literal["stuck", "blocked", "liquid"] | None = None
    title: str | None = None
    # Figures from the last refresh; None for the built-in fallback list.
    paper_usd: float | None = None
    receive_usd: float | None = None
    loss_pct: float | None = None


class Examples(BaseModel):
    generated_at: str | None  # None: built-in list, no figures
    examples: list[Example]


class ReceiptLeg(BaseModel):
    """One pool hop of a swap, priced against the pool just before it."""

    pool: str
    dex: str | None
    side: Literal["buy", "sell"]  # of the pool's base token
    token_symbol: str
    fill_price: float  # what this hop filled at, in price_unit per token
    ref_price: float | None  # the pool's mid just before: mean of its last buy and sell in earlier blocks
    price_unit: str
    volume_usd: float
    cost_usd: float | None  # paid over ref_price; negative = better than it
    ref_age_s: float | None
    two_sided: bool | None
    confidence: Literal["high", "medium", "low"] | None


class ReceiptSwap(BaseModel):
    tx: str
    time: str
    paid_symbol: str
    paid_mint: str
    got_symbol: str
    got_mint: str
    volume_usd: float  # what went in: parallel hops add up, a chain counts its first hop
    cost_usd: float | None  # all hops added up; None when a hop has no reference
    cost_pct: float | None
    confidence: Literal["high", "medium", "low"] | None  # the weakest hop
    ref_age_s: float | None
    legs: list[ReceiptLeg]


class ReceiptReport(BaseModel):
    wallet: str
    days: int
    swaps_found: int
    volume_found_usd: float
    swaps_checked: int  # the largest ones, up to a cap
    volume_checked_usd: float
    counted_swaps: int  # high or medium confidence: these make the headline
    counted_volume_usd: float
    overpaid_usd: float
    overpaid_pct: float | None
    low_swaps: int
    low_overpaid_usd: float
    unscored_swaps: int
    swaps: list[ReceiptSwap]  # most overpaid first
    meta: ReportMeta
