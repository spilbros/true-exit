"""Risk flags for a token position. Pure functions, no I/O.

Every flag is derived from one CoinGecko response and carries what it is based
on, so the UI can show the evidence. A check that has no data is reported as
"unavailable", never as passed.

Thresholds are judgement calls documented on the Methodology page; they flag
things that make an exit harder or riskier, not whether to buy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

Severity = Literal["high", "medium", "info"]
CheckStatus = Literal["ok", "flagged", "unavailable"]

CONCENTRATION_TOP_N = 10
CONCENTRATION_HIGH_PCT = 50.0
CONCENTRATION_MEDIUM_PCT = 25.0
OWN_SHARE_INFO_PCT = 0.5  # the user's own wallet holds a notable share of supply
DEV_HOLDING_MEDIUM_PCT = 5.0
THIN_LIQUIDITY_HIGH_USD = 10_000
THIN_LIQUIDITY_MEDIUM_USD = 50_000
# Cost of the exit at the size being checked (full position, or the buy's round trip).
EXIT_COST_HIGH_PCT = 30.0
EXIT_COST_MEDIUM_PCT = 10.0
LIQUIDITY_EVENTS_WINDOW = timedelta(days=7)
LIQUIDITY_REMOVED_HIGH = 0.30  # share of the pool's liquidity a week ago
LIQUIDITY_REMOVED_MEDIUM = 0.10

SOLSCAN_TX = "https://solscan.io/tx/"


@dataclass(frozen=True)
class RiskFlag:
    code: str
    severity: Severity
    title: str
    detail: str
    links: tuple[str, ...] = ()


@dataclass
class RiskReport:
    flags: list[RiskFlag] = field(default_factory=list)
    checks: dict[str, CheckStatus] = field(default_factory=dict)

    def _record(self, check: str, flag: RiskFlag | None) -> None:
        if flag is not None:
            self.flags.append(flag)
        # A check stays "flagged" once any of its flags fired.
        if self.checks.get(check) != "flagged":
            self.checks[check] = "flagged" if flag and flag.severity != "info" else "ok"


# Regulated stablecoins keep mint and freeze authority by design (issuance, court
# orders); on them it is a fact worth knowing, not a rug signal.
ISSUER_STABLECOINS = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "Circle",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "Tether",  # USDT
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "Paxos",  # PYUSD
}


def authority_flags(info: dict | None, report: RiskReport, mint: str | None = None) -> None:
    issuer = ISSUER_STABLECOINS.get(mint or "")
    if issuer and info is not None and "yes" in (info.get("mint_authority"), info.get("freeze_authority")):
        report._record("mint_authority", RiskFlag(
            "mint_authority", "info", "Issuer-controlled stablecoin",
            f"{issuer} can create new tokens and freeze wallets by design, as regulated "
            "stablecoins do. Normal for this token, not a rug signal.",
        ))
        report.checks["freeze_authority"] = "ok"
        return
    if info is None:
        report.checks["mint_authority"] = report.checks["freeze_authority"] = "unavailable"
        return
    mint = info.get("mint_authority")
    if mint not in ("yes", "no"):
        report.checks["mint_authority"] = "unavailable"
    else:
        report._record("mint_authority", RiskFlag(
            "mint_authority", "high", "Supply can be increased",
            "The token's mint authority is still active: its owner can create new tokens "
            "at any time, diluting holders and the pools you would sell into.",
        ) if mint == "yes" else None)
    freeze = info.get("freeze_authority")
    if freeze not in ("yes", "no"):
        report.checks["freeze_authority"] = "unavailable"
    else:
        report._record("freeze_authority", RiskFlag(
            "freeze_authority", "high", "Your tokens can be frozen",
            "The token's freeze authority is still active: its owner can block any wallet "
            "from moving or selling the token.",
        ) if freeze == "yes" else None)
    if info.get("is_honeypot") is True:
        report._record("honeypot", RiskFlag(
            "honeypot", "high", "Flagged as a honeypot",
            "CoinGecko marks this token as a honeypot: buying works, selling may not.",
        ))
    dev = _float(info.get("developer_holding_percentage"))
    if dev is not None:
        report._record("developer_holding", RiskFlag(
            "developer_holding", "medium", "Developer holds a large share",
            f"The developer wallet holds {dev:.1f}% of supply and can sell into the same pools.",
        ) if dev >= DEV_HOLDING_MEDIUM_PCT else None)


TRANSFER_FEE_MEDIUM_BPS = 100  # 1% or more kept from every transfer


def transfer_fee_flags(bps: int | None, adjustable: bool, report: RiskReport) -> None:
    """Token-2022 transfer fee, read on-chain from the mint account."""
    if bps is None:
        report.checks["transfer_fee"] = "unavailable"
        return
    if bps <= 0:
        report._record("transfer_fee", None)
        return
    severity: Severity = "medium" if bps >= TRANSFER_FEE_MEDIUM_BPS else "info"
    report._record("transfer_fee", RiskFlag(
        "transfer_fee", severity, f"Every transfer costs {bps / 100:g}%",
        f"The token keeps {bps / 100:g}% of every transfer, including your sale; it is included "
        "in the figures above."
        + (" Its issuer can change the rate." if adjustable else ""),
    ))


NO_CONCENTRATION_CHECK = frozenset({*ISSUER_STABLECOINS, "So11111111111111111111111111111111111111112"})


def holder_flags(holders: list[dict] | None, wallet: str | None, report: RiskReport,
                 concentration: bool = True) -> None:
    """Concentration among the largest unlabeled holders.

    Labeled addresses (liquidity pools, exchanges) are excluded: an LP account
    holding 20% of supply is the exit liquidity itself, not a seller. The user's
    own wallet is excluded too and reported separately.
    """
    if not holders:
        report.checks["holder_concentration"] = "unavailable"
        return
    own = next((h for h in holders if wallet and h.get("address") == wallet), None)
    others = [
        h for h in holders
        if h.get("label") is None and h.get("address") != wallet and _float(h.get("percentage")) is not None
    ]
    others.sort(key=lambda h: _float(h["percentage"]) or 0.0, reverse=True)
    top = others[:CONCENTRATION_TOP_N]
    share = sum(_float(h["percentage"]) or 0.0 for h in top)
    severity: Severity | None = (
        "high" if share >= CONCENTRATION_HIGH_PCT else "medium" if share >= CONCENTRATION_MEDIUM_PCT else None
    ) if concentration else None
    report._record("holder_concentration", RiskFlag(
        "holder_concentration", severity, "Few wallets hold most of the supply",
        f"The {len(top)} largest holders (excluding pools and exchanges) own {share:.1f}% of supply. "
        "If they sell first, the price you exit at drops. Some may be team, treasury or DAO wallets, "
        "which we can't tell apart from traders.",
    ) if severity else None)
    own_pct = _float(own.get("percentage")) if own else None
    if own_pct is not None and own_pct >= OWN_SHARE_INFO_PCT:
        report.flags.append(RiskFlag(
            "own_share", "info", "You are a top holder",
            f"This wallet holds {own_pct:.2f}% of supply (rank #{own.get('rank')}). "
            "Selling it moves the price for everyone, starting with you.",
        ))


def liquidity_flags(exit_liquidity_usd: float, has_market_price: bool, report: RiskReport) -> None:
    if exit_liquidity_usd < THIN_LIQUIDITY_HIGH_USD:
        severity: Severity | None = "high"
    elif exit_liquidity_usd < THIN_LIQUIDITY_MEDIUM_USD:
        severity = "medium"
    else:
        severity = None
    report._record("thin_liquidity", RiskFlag(
        "thin_liquidity", severity, "Thin liquidity",
        f"Only ${exit_liquidity_usd:,.0f} of liquidity across the pools you can sell into. "
        "Even small sells move the price.",
    ) if severity else None)
    report._record("recent_trades", None if has_market_price else RiskFlag(
        "no_recent_trades", "medium", "No trades in the last 24 hours",
        "CoinGecko has no current price for this token; the on-screen value may be stale.",
    ))


def liquidity_removal_flags(
    events_by_pool: dict[str, list[dict] | None],
    tracked_liquidity_usd: float,
    now: datetime,
    report: RiskReport,
) -> None:
    """Net liquidity withdrawn over the last week from pools CoinGecko tracks.

    `events_by_pool` maps pool address -> events (newest first), or None when
    CoinGecko does not track the pool's DEX. `tracked_liquidity_usd` is the
    current liquidity of the tracked pools.
    """
    tracked = {p: ev for p, ev in events_by_pool.items() if ev is not None}
    if not tracked:
        report.checks["liquidity_removal"] = "unavailable"
        return
    since = now - LIQUIDITY_EVENTS_WINDOW
    removed = added = 0.0
    removals: list[tuple[float, str]] = []
    for events in tracked.values():
        for e in events:
            a = e.get("attributes", e)
            ts = _parse_ts(a.get("block_timestamp"))
            usd = _float(a.get("volume_in_usd"))
            if ts is None or usd is None or ts < since:
                continue
            if a.get("kind") == "remove":
                removed += usd
                removals.append((usd, a.get("tx_hash", "")))
            elif a.get("kind") == "add":
                added += usd
    net = removed - added
    before = tracked_liquidity_usd + max(net, 0.0)
    share = net / before if before > 0 else 0.0
    severity: Severity | None = (
        "high" if share >= LIQUIDITY_REMOVED_HIGH else "medium" if share >= LIQUIDITY_REMOVED_MEDIUM else None
    )
    removals.sort(reverse=True)
    report._record("liquidity_removal", RiskFlag(
        "liquidity_removed", severity, "Liquidity was pulled recently",
        f"${net:,.0f} net was withdrawn from this token's pools in the last 7 days, "
        f"{share * 100:.0f}% of their liquidity. Less liquidity means a costlier exit.",
        tuple(SOLSCAN_TX + tx for _, tx in removals[:3] if tx),
    ) if severity else None)


def assess(
    *,
    info: dict | None,
    holders: list[dict] | None,
    wallet: str | None,
    exit_liquidity_usd: float,
    has_market_price: bool,
    events_by_pool: dict[str, list[dict] | None],
    tracked_liquidity_usd: float,
    now: datetime,
    transfer_fee_bps: int | None = None,
    transfer_fee_adjustable: bool = False,
    mint: str | None = None,
) -> RiskReport:
    report = RiskReport()
    authority_flags(info, report, mint)
    # SOL and issuer stablecoins sit in exchange, bridge and protocol wallets by the
    # billion; their top holders say nothing about a dump risk. The own-share note stays.
    holder_flags(holders, wallet, report, concentration=mint not in NO_CONCENTRATION_CHECK)
    liquidity_flags(exit_liquidity_usd, has_market_price, report)
    liquidity_removal_flags(events_by_pool, tracked_liquidity_usd, now, report)
    transfer_fee_flags(transfer_fee_bps, transfer_fee_adjustable, report)
    order = {"high": 0, "medium": 1, "info": 2}
    report.flags.sort(key=lambda f: order[f.severity])
    return report


def exit_cost_flags(loss_pct: float, what: str, report: RiskReport) -> None:
    """Pool liquidity alone can look fine while this particular size is too big for it.

    `what` names the size, e.g. "Selling your whole position" or "A $500 round trip".
    """
    if loss_pct >= EXIT_COST_HIGH_PCT:
        severity: Severity | None = "high"
    elif loss_pct >= EXIT_COST_MEDIUM_PCT:
        severity = "medium"
    else:
        severity = None
    report._record("exit_cost", RiskFlag(
        "exit_cost", severity, "Too big for its pools",
        f"{what} costs {loss_pct:.0f}% to price impact and fees. "
        f"Under {EXIT_COST_MEDIUM_PCT:.0f}% passes this check.",
    ) if severity else None)
    order = {"high": 0, "medium": 1, "info": 2}
    report.flags.sort(key=lambda f: order[f.severity])


def _float(v: object) -> float | None:
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _parse_ts(v: object) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
