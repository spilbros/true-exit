"""Slippage receipt: what a wallet paid on its own swaps over the market price just before
each one. Pure functions over CoinGecko trade records (wallet trades and pool trades).

Reference price. A swap's own fill is moved by the swap itself, so the reference is taken
from the same pool *before* it: the latest buy and the latest sell in earlier blocks. A buy
fills above the pool's mid price and a sell below it (fee plus price impact), so the mean of
the two is a fair mid. Prices are in the pool's quote token (SOL, USDC...), so a move in
SOL's dollar price between the two trades doesn't count as slippage.

Cost of one leg, against that mid m and the leg's fill price p:
    buy:  paid V for tokens worth V·m/p   -> cost = V·(1 − m/p)
    sell: got V for tokens worth V·m/p    -> cost = V·(m/p − 1)
Positive = the wallet paid more than the market price (fees, price impact, a sandwich);
negative = it did better than the reference (the price moved its way in between).

A routed swap is one transaction with several legs; legs are scored one by one and grouped
back by transaction. Its size is what went in: legs split across pools in parallel add up,
a chain (SOL -> USDC -> token) counts only its first hop.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

HIGH_MAX_AGE_S = 60  # both sides of the reference within a minute before the swap
MEDIUM_MAX_AGE_S = 300  # within 5 minutes: older, and the price drift of a thin pool reads as slippage
PAIR_SPAN_S = 300  # the buy and sell used for the mid at most 5 minutes apart


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


@dataclass(frozen=True)
class Leg:
    """One swap leg in one pool. `price` is the pool's base token, in the quote token."""

    tx: str
    pool: str
    dex: str | None
    block: int
    ts: float
    side: str  # "buy" or "sell" of the pool's base token
    token: str  # the base token's mint
    other: str  # the mint on the other side of the leg
    price: float
    volume_usd: float
    in_quote: bool  # price is in the quote token (False: fell back to USD)

    @property
    def paid(self) -> str:
        """The mint this leg took from the wallet's side."""
        return self.other if self.side == "buy" else self.token

    @property
    def got(self) -> str:
        return self.token if self.side == "buy" else self.other

    @staticmethod
    def parse(rec: dict) -> Leg | None:
        a = rec.get("attributes") or rec
        side = a.get("kind")
        if side not in ("buy", "sell"):
            return None
        # buy: the base token is what came in; sell: what went out
        token, other = (a.get("to_token_address"), a.get("from_token_address")) if side == "buy" else (
            a.get("from_token_address"), a.get("to_token_address"))
        key = "to" if side == "buy" else "from"
        price, in_quote = _f(a.get(f"price_{key}_in_currency_token")), True
        if price is None:
            price, in_quote = _f(a.get(f"price_{key}_in_usd")), False
        vol = _f(a.get("volume_in_usd"))
        if price is None or vol is None or not a.get("tx_hash") or a.get("block_number") is None:
            return None
        return Leg(
            tx=a["tx_hash"], pool=a.get("pool_address") or "", dex=a.get("pool_dex"),
            block=int(a["block_number"]), ts=_ts(a["block_timestamp"]), side=side,
            token=token or "", other=other or "", price=price, volume_usd=vol, in_quote=in_quote,
        )


@dataclass(frozen=True)
class Reference:
    mid: float
    age_s: float  # swap time minus the older of the trades used
    two_sided: bool
    confidence: str  # high / medium / low


def reference(leg: Leg, pool_trades: list[dict]) -> Reference | None:
    """Mid price of the pool just before `leg`, from its trades in earlier blocks."""
    before = [t for t in (Leg.parse(r) for r in pool_trades)
              if t and t.block < leg.block and t.in_quote == leg.in_quote and t.token == leg.token]
    if not before:
        return None
    before.sort(key=lambda t: (t.block, t.ts), reverse=True)
    last = before[0]
    opposite = next((t for t in before if t.side != last.side and last.ts - t.ts <= PAIR_SPAN_S), None)
    if opposite:
        mid = (last.price + opposite.price) / 2
        age = leg.ts - opposite.ts
    else:
        mid, age = last.price, leg.ts - last.ts
    if opposite and age <= HIGH_MAX_AGE_S:
        conf = "high"
    elif opposite and age <= MEDIUM_MAX_AGE_S:
        conf = "medium"
    else:
        conf = "low"  # one-sided (biased by that trade's own fee) or stale
    return Reference(mid=mid, age_s=max(age, 0.0), two_sided=opposite is not None, confidence=conf)


def leg_cost_usd(leg: Leg, mid: float) -> float:
    """What the leg paid over the reference mid, in USD (negative: better than it)."""
    r = mid / leg.price
    return leg.volume_usd * (1 - r) if leg.side == "buy" else leg.volume_usd * (r - 1)


@dataclass
class ScoredLeg:
    leg: Leg
    ref: Reference | None

    @property
    def cost_usd(self) -> float | None:
        return leg_cost_usd(self.leg, self.ref.mid) if self.ref else None


@dataclass
class Swap:
    """One transaction: its legs, scored."""

    tx: str
    ts: float
    legs: list[ScoredLeg] = field(default_factory=list)

    @property
    def volume_usd(self) -> float:
        """The swap's size. Legs split across pools in parallel add up; a chain
        (SOL -> USDC -> token) counts one hop, not each."""
        made = {s.leg.got for s in self.legs}
        spent = {s.leg.paid for s in self.legs}
        entry = sum(s.leg.volume_usd for s in self.legs if s.leg.paid not in made)
        exit_ = sum(s.leg.volume_usd for s in self.legs if s.leg.got not in spent)
        # Larger of what went in and what came out: a swap paid partly in USDC (routed via SOL)
        # and partly in SOL would otherwise count only the USDC part.
        return max(entry, exit_) or max(s.leg.volume_usd for s in self.legs)

    @property
    def ends(self) -> tuple[str, str]:
        """(mint paid, mint received) for the whole transaction."""
        made = {s.leg.got for s in self.legs}
        spent = {s.leg.paid for s in self.legs}
        paid = next((s.leg.paid for s in self.legs if s.leg.paid not in made), self.legs[0].leg.paid)
        got = next((s.leg.got for s in self.legs if s.leg.got not in spent), self.legs[-1].leg.got)
        return paid, got

    @property
    def scored(self) -> bool:
        return all(s.ref is not None for s in self.legs)

    @property
    def confidence(self) -> str | None:
        if not self.scored:
            return None
        order = ["low", "medium", "high"]
        return min((s.ref.confidence for s in self.legs), key=order.index)  # the weakest leg

    @property
    def cost_usd(self) -> float | None:
        return sum(s.cost_usd for s in self.legs) if self.scored else None

    @property
    def cost_pct(self) -> float | None:
        c = self.cost_usd
        return c / self.volume_usd * 100 if c is not None and self.volume_usd else None


def group_swaps(records: list[dict]) -> list[Swap]:
    """Wallet trade records -> swaps (one per transaction), largest first."""
    by_tx: dict[str, Swap] = {}
    for leg in (Leg.parse(r) for r in records):
        if leg is None:
            continue
        s = by_tx.setdefault(leg.tx, Swap(tx=leg.tx, ts=leg.ts))
        s.legs.append(ScoredLeg(leg, None))
    return sorted(by_tx.values(), key=lambda s: s.volume_usd, reverse=True)


@dataclass(frozen=True)
class Totals:
    swaps: int  # scored with high or medium confidence: the headline
    volume_usd: float
    cost_usd: float
    low_swaps: int  # scored, but the reference is thin or stale: shown, not added up
    low_cost_usd: float
    unscored: int  # no trade in the pool before the swap within the window

    @property
    def cost_pct(self) -> float | None:
        return self.cost_usd / self.volume_usd * 100 if self.volume_usd else None


def totals(swaps: list[Swap]) -> Totals:
    good = [s for s in swaps if s.confidence in ("high", "medium")]
    low = [s for s in swaps if s.confidence == "low"]
    return Totals(
        swaps=len(good),
        volume_usd=sum(s.volume_usd for s in good),
        cost_usd=sum(s.cost_usd for s in good),
        low_swaps=len(low),
        low_cost_usd=sum(s.cost_usd for s in low),
        unscored=sum(1 for s in swaps if not s.scored),
    )
