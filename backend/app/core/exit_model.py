"""Exit model: how many USD a seller actually receives for a given token amount.

Pure functions, no I/O. Each pool is modelled as a constant-product (x*y=k) pool
built from its current token balances. A sell order is split across pools the way
an optimal router would: every pool that receives flow ends at the same marginal
price, which maximises total output for constant-product curves.

For concentrated-liquidity pools (CLMM / DLMM) the constant-product curve built
from raw balances is only an approximation; callers flag those results with lower
confidence. A pool whose liquidity is known level by level (Meteora DLMM bins read
on-chain) carries it as a book: `bids` pay a seller, `asks` fill a buyer, each level
a fixed price, exactly how the pool fills a swap.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Pool:
    address: str
    dex: str
    token_reserve: float  # balance of the token being sold, in token units
    quote_reserve: float  # balance of the other side, in quote-token units
    quote_price_usd: float  # USD price of one quote token
    fee: float  # swap fee as a fraction, e.g. 0.0025
    concentrated: bool = False  # CLMM / DLMM: constant-product is an approximation
    # Concentrated pools read on-chain: reserves above are virtual (from active
    # liquidity L), deeper than what the pool holds. The pool still cannot pay out
    # more than its real balances, and its liquidity is what it really holds.
    quote_cap: float = math.inf  # most quote the pool can pay a seller
    token_cap: float = math.inf  # most token the pool can pay a buyer
    tvl_usd: float = 0.0  # real value held, when the reserves are virtual
    # Price levels, when known (DLMM bins): bids (quote per token, quote paid), best
    # first, fill a seller; asks (quote per token, tokens sold), best first, fill a
    # buyer. With bids, reserves above only carry the spot price and depth summary.
    bids: tuple[tuple[float, float], ...] = ()
    asks: tuple[tuple[float, float], ...] = ()
    # Running totals over `bids` for bisection, built once with the book (see with_book).
    book_index: tuple | None = field(default=None, compare=False, repr=False)

    @property
    def liquidity_usd(self) -> float:
        return self.tvl_usd or self.quote_reserve * self.quote_price_usd * 2

    @property
    def active_liquidity(self) -> bool:
        return self.quote_cap < math.inf


def anchored_pool(
    address: str,
    dex: str,
    token_balance: float,
    quote_balance: float,
    token_price_in_quote: float,
    quote_price_usd: float,
    fee: float,
    concentrated: bool,
) -> Pool:
    """Build a Pool whose curve passes through the pool's reported spot price.

    Constant-product: keep the pool depth k = x*y from the balances and re-centre
    the reserves on the reported price. When balances and price agree this equals
    using the balances directly; when the two snapshots drift apart (seen on live
    data, a few percent) it stops the model from inventing a better-than-market
    price for small sells.

    Concentrated liquidity: the balance ratio says nothing about the price (a pool
    whose price left its range holds only one token), so we build a virtual
    constant-product pool with the same total value, split 50/50 at the price,
    but with no more quote than the pool actually holds.
    """
    if token_balance <= 0 or quote_balance <= 0 or token_price_in_quote <= 0:
        return Pool(address, dex, 0.0, 0.0, quote_price_usd, fee, concentrated)
    if not concentrated:
        k = token_balance * quote_balance
        return Pool(
            address,
            dex,
            token_reserve=math.sqrt(k / token_price_in_quote),
            quote_reserve=math.sqrt(k * token_price_in_quote),
            quote_price_usd=quote_price_usd,
            fee=fee,
            concentrated=False,
        )
    # A pool can never pay a seller more quote than it holds: when the price sits
    # near the top of the pool's ranges most of its value is the token itself.
    quote_reserve = min((token_balance * token_price_in_quote + quote_balance) / 2, quote_balance)
    return Pool(
        address,
        dex,
        token_reserve=quote_reserve / token_price_in_quote,
        quote_reserve=quote_reserve,
        quote_price_usd=quote_price_usd,
        fee=fee,
        concentrated=True,
    )


def book_pool(address: str, dex: str, bids: list[tuple[float, float]], asks: list[tuple[float, float]],
              spot_in_quote: float, quote_price_usd: float, fee: float, tvl_usd: float) -> Pool:
    """A pool given level by level. Reserves summarise it: all bid quote at the spot price."""
    bids = sorted(((p, q) for p, q in bids if p > 0 and q > 0), reverse=True)
    asks = sorted((p, t) for p, t in asks if p > 0 and t > 0)
    quote = sum(q for _, q in bids)
    return with_book(Pool(address, dex, token_reserve=quote / spot_in_quote if spot_in_quote > 0 else 0.0,
                          quote_reserve=quote, quote_price_usd=quote_price_usd, fee=fee, concentrated=True,
                          quote_cap=quote, token_cap=sum(t for _, t in asks), tvl_usd=tvl_usd,
                          bids=tuple(bids), asks=tuple(asks)))


def reprice(pool: Pool, price_in_quote: float) -> Pool:
    """A book pool with every level moved by the same factor, so its spot is `price_in_quote`."""
    spot = pool.quote_reserve / pool.token_reserve
    f = price_in_quote / spot
    return with_book(replace(pool, token_reserve=pool.quote_reserve / price_in_quote,
                             bids=tuple((p * f, q) for p, q in pool.bids), asks=tuple((p * f, t) for p, t in pool.asks)))


def scaled(pool: Pool, k: float) -> Pool:
    """Same prices, `k` times the depth."""
    return with_book(replace(pool, token_reserve=pool.token_reserve * k, quote_reserve=pool.quote_reserve * k,
                             quote_cap=pool.quote_cap * k, token_cap=pool.token_cap * k, tvl_usd=pool.tvl_usd * k,
                             bids=tuple((p, q * k) for p, q in pool.bids), asks=tuple((p, t * k) for p, t in pool.asks)))


def _index_of(bids: tuple[tuple[float, float], ...]) -> tuple[list[float], list[float], list[float]]:
    """Negated prices (ascending, for bisect) and running token and quote totals before each level."""
    neg, tok, quote = [], [0.0], [0.0]
    for p, q in bids:
        neg.append(-p)
        tok.append(tok[-1] + q / p)
        quote.append(quote[-1] + q)
    return neg, tok, quote


def with_book(pool: Pool) -> Pool:
    """The pool with its bid index built (every book pool goes through here)."""
    return replace(pool, book_index=_index_of(pool.bids)) if pool.bids else pool


def _book_index(pool: Pool) -> tuple[list[float], list[float], list[float]]:
    return pool.book_index if pool.book_index is not None else _index_of(pool.bids)


def _book_output(pool: Pool, tokens_in: float) -> float:
    """Quote paid for `tokens_in` (after fee) walking the bids from the best price down."""
    _, tok, quote = _book_index(pool)
    i = bisect_right(tok, tokens_in) - 1  # levels 0..i-1 are emptied
    if i >= len(pool.bids):
        return quote[-1]  # past the last level the pool has nothing left to pay
    return quote[i] + (tokens_in - tok[i]) * pool.bids[i][0]


def curve_steps(segments: list[tuple[float, float, float]], base_decimals: int,
                quote_decimals: int) -> list[tuple[float, float]]:
    """A concentrated-liquidity curve walked away from the price, as fixed-price steps.

    `segments`: (liquidity L, sqrt price start, sqrt price end) in raw units, in walking
    order, each inside one tick range (constant L). Over a step the pool trades
    dx = L(1/s_lo - 1/s_hi) base for dy = L(s_hi - s_lo) quote. Steps start at 0.01%
    of price and grow to 1%, so small trades see the exact curve and large ones stay
    cheap to evaluate. Returns (base, quote, raw sqrt price mid-step) per step, in token units.
    """
    out: list[tuple[float, float, float]] = []
    step = 0.0001
    for liq, s_from, s_to in segments:
        if liq <= 0 or s_from <= 0 or s_to <= 0 or s_from == s_to:
            continue
        down = s_to < s_from
        s = s_from
        while (s > s_to) if down else (s < s_to):
            nxt = s * math.sqrt(1 - step) if down else s * math.sqrt(1 + step)
            nxt = max(nxt, s_to) if down else min(nxt, s_to)
            lo, hi = min(s, nxt), max(s, nxt)
            dx = liq * (1 / lo - 1 / hi) / 10**base_decimals
            dy = liq * (hi - lo) / 10**quote_decimals
            if dx > 0 and dy > 0:
                out.append((dx, dy, math.sqrt(lo * hi)))
            s = nxt
            step = min(step * 1.5, 0.01)
    return out


def pool_output_usd(pool: Pool, amount: float) -> float:
    """USD received for selling `amount` tokens into a single pool."""
    if amount <= 0:
        return 0.0
    if pool.bids:
        return _book_output(pool, amount * (1 - pool.fee)) * pool.quote_price_usd
    effective = amount * (1 - pool.fee)
    quote_out = pool.quote_reserve * effective / (pool.token_reserve + effective)
    return min(quote_out, pool.quote_cap) * pool.quote_price_usd


def _marginal_at_zero(pool: Pool) -> float:
    """USD per token for an infinitesimal sell (pool spot price net of fee)."""
    if pool.bids:
        return pool.quote_price_usd * (1 - pool.fee) * pool.bids[0][0]
    return pool.quote_price_usd * (1 - pool.fee) * pool.quote_reserve / pool.token_reserve


def _amount_at_marginal(pool: Pool, marginal: float) -> float:
    """Token amount sold into `pool` at which its marginal USD price drops to `marginal`.

    From d(out)/dq = P*y*x*(1-f) / (x + q(1-f))^2 = marginal. A book fills every
    level priced at or above it.
    """
    if pool.bids:
        neg, tok, _ = _book_index(pool)
        n = bisect_right(neg, -marginal / ((1 - pool.fee) * pool.quote_price_usd))  # levels priced >= that
        return tok[n] / (1 - pool.fee)
    x, y, g, p = pool.token_reserve, pool.quote_reserve, 1 - pool.fee, pool.quote_price_usd
    q = (math.sqrt(x * y * g * p / marginal) - x) / g
    if pool.quote_cap < y:  # past the point where the pool runs out of quote, selling more pays nothing
        q = min(q, pool.quote_cap * x / (y - pool.quote_cap) / g)
    return max(0.0, q)


# Bisection steps on a log-price interval of 1e12: after ~60 steps the interval
# is below float precision, so 80 is exact for practical purposes.
_SPLIT_ITERATIONS = 80


@dataclass(frozen=True)
class SplitResult:
    amounts: tuple[float, ...]  # tokens routed to each pool, same order as input
    output_usd: float


def optimal_split(pools: list[Pool], amount: float) -> SplitResult:
    """Split a sell of `amount` tokens across pools to maximise USD received."""
    usable = [p for p in pools if p.token_reserve > 0 and p.quote_reserve > 0]
    if amount <= 0 or not usable:
        return SplitResult(tuple(0.0 for _ in pools), 0.0)

    # Bisect on the common marginal price (log scale): total routed amount is
    # monotonically decreasing in the marginal price.
    hi = max(_marginal_at_zero(p) for p in usable)
    lo = hi * 1e-12
    for _ in range(_SPLIT_ITERATIONS):
        mid = math.sqrt(lo * hi)
        routed = sum(_amount_at_marginal(p, mid) for p in usable)
        if routed > amount:
            lo = mid
        else:
            hi = mid
    # Fill exactly: what every pool takes at `hi` (routes no more than `amount`), plus the
    # rest from the pools that take more at `lo`. A book takes a whole price level at
    # once, so the routed total jumps there; scaling one side's amounts to `amount` would
    # hand the jump to the wrong pools (or round a lone book down to nothing).
    at_hi = [_amount_at_marginal(p, hi) if p in usable else 0.0 for p in pools]
    at_lo = [_amount_at_marginal(p, lo) if p in usable else 0.0 for p in pools]
    rest = amount - sum(at_hi)
    room = [max(b - a, 0.0) for a, b in zip(at_hi, at_lo)]
    total_room = sum(room)
    if rest > 0 and total_room > 0:
        amounts = tuple(a + rest * r / total_room for a, r in zip(at_hi, room))
    else:
        total = sum(at_hi)
        amounts = tuple(a * amount / total for a in at_hi) if total > 0 else tuple(0.0 for _ in pools)
    output = sum(pool_output_usd(p, a) for p, a in zip(pools, amounts))
    return SplitResult(amounts, output)


def loss_pct(amount: float, price_usd: float, output_usd: float) -> float:
    """Share of the on-screen value lost on exit, in percent."""
    paper = amount * price_usd
    if paper <= 0:
        return 0.0
    return (1 - output_usd / paper) * 100


def max_amount_within_loss(pools: list[Pool], price_usd: float, max_loss_pct: float) -> float:
    """Largest token amount that can be sold losing at most `max_loss_pct` percent.

    Loss grows monotonically with size (each extra token sells at a lower marginal
    price), so we bisect on the amount. Returns 0 when even a tiny sell loses
    more than that (e.g. pool fees above the threshold).
    """
    usable = [p for p in pools if p.token_reserve > 0 and p.quote_reserve > 0]
    if not usable or price_usd <= 0:
        return 0.0

    def loss(amount: float) -> float:
        return loss_pct(amount, price_usd, optimal_split(usable, amount).output_usd)

    total_reserve = sum(p.token_reserve for p in usable)
    lo, hi = 0.0, total_reserve * 100  # selling 100x all reserves loses ~99%
    if loss(total_reserve * 1e-9) > max_loss_pct:
        return 0.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if loss(mid) <= max_loss_pct:
            lo = mid
        else:
            hi = mid
    return lo


def buy_side(pool: Pool, token_price_usd: float) -> Pool:
    """The same pool seen from a buyer: USD in, token value (at market price) out.

    Buying the token with the pool's quote asset is selling quote into the pool.
    Express the quote reserve in USD and value the token reserve at the market
    price, and every sell-side function (optimal_split, loss_pct,
    max_amount_within_loss with price 1.0) answers buy-side questions in USD.
    Assumes the buyer holds whatever quote asset each pool needs (SOL, USDC...),
    as a router does by converting first.
    """
    if pool.bids and not pool.asks:  # a book with nothing to sell a buyer
        return Pool(pool.address, pool.dex, 0.0, 0.0, token_price_usd, pool.fee, True)
    return with_book(Pool(
        pool.address,
        pool.dex,
        token_reserve=pool.quote_reserve * pool.quote_price_usd,
        quote_reserve=pool.token_reserve,
        quote_price_usd=token_price_usd,
        fee=pool.fee,
        concentrated=pool.concentrated,
        quote_cap=pool.token_cap,
        token_cap=pool.quote_cap * pool.quote_price_usd,
        tvl_usd=pool.tvl_usd,
        # A buyer takes the asks: USD in at 1 / (price in USD) tokens per dollar.
        bids=tuple((1 / (p * pool.quote_price_usd), t) for p, t in pool.asks),
        asks=tuple((1 / (p * pool.quote_price_usd), q * pool.quote_price_usd) for p, q in pool.bids),
    ))
