"""Solana Actions (Blink) payloads for the pre-trade check: "Check before you buy".

Pure functions over a TradeCheckReport, no I/O. Check buttons POST back here and
get the result as an inline next action (spec v2 `post` response). Buy buttons
are `transaction` actions: the API returns an unsigned Jupiter swap (SOL in) that
the user's wallet signs; the label carries the round-trip cost, and the buy is
withheld when the token can trap the buyer (see `buy_block_reason`).
Spec: solana-developers/solana-actions, packages/actions-spec (v2).
"""

from __future__ import annotations

import math

from app.core.risk import ISSUER_STABLECOINS
from app.schemas import TradeCheckReport

ACTION_VERSION = "2.4"
SOLANA_MAINNET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,PUT,OPTIONS",
    "Access-Control-Allow-Headers": (
        "Content-Type, Authorization, Content-Encoding, Accept-Encoding, "
        "X-Accept-Action-Version, X-Accept-Blockchain-Ids"
    ),
    "Access-Control-Expose-Headers": "X-Action-Version, X-Blockchain-Ids",
    "X-Action-Version": ACTION_VERSION,
    "X-Blockchain-Ids": SOLANA_MAINNET,
}
PRESETS_USD = (100, 500, 1_000)
SAFE_BUDGET_PCT = 3.0  # "max safe" = largest buy whose round trip stays within this
MIN_BUY_USD = 10.0
SOL_MINT = "So11111111111111111111111111111111111111112"
STABLECOIN_BLOCK = "{symbol} is a dollar stablecoin, already cash: swap it directly in your wallet. This blink is for tokens whose exit can cost you."
ICON_PATH = "/blink-icon.png"
DISCLAIMER = "Estimates from live Solana pools and CoinGecko data, checked against a live Jupiter quote. Not financial advice."


def _usd(v: float) -> str:
    if v >= 100:
        return f"${v:,.0f}"
    return f"${v:,.2f}"


def _price(v: float | None) -> str:
    if v is None:
        return "no recent price"
    if v >= 1:
        return f"${v:,.2f}"
    if v <= 0:
        return "$0"
    # Four significant figures in plain decimals: $0.000001916, never $1.916e-06.
    return "$" + f"{v:.{max(4, 3 - math.floor(math.log10(v)))}f}"


def actions_json() -> dict:
    """Root actions.json: a TrueExit token page URL unfurls into its blink."""
    return {
        "rules": [
            {"pathPattern": "/token/*", "apiPath": "/api/actions/token/*"},
            {"pathPattern": "/api/actions/**", "apiPath": "/api/actions/**"},
        ]
    }


def _amount_actions(mint: str) -> list[dict]:
    href = f"/api/actions/token/{mint}"
    return [
        *({"type": "post", "label": _usd(u), "href": f"{href}?usd={u}"} for u in PRESETS_USD),
        {
            "type": "post",
            "label": "Check",
            "href": f"{href}?usd={{usd}}",
            "parameters": [{"name": "usd", "label": "Buy size in USD", "type": "number", "min": 1, "required": True}],
        },
    ]


def buy_block_reason(report: TradeCheckReport) -> str | None:
    """Why the blink won't offer a buy, or None. Only facts that can trap a buyer."""
    codes = {f.code for f in report.flags if f.severity == "high"}
    if report.token.mint == SOL_MINT:
        return "This blink pays in SOL, so it can't buy SOL itself."
    if report.token.mint in ISSUER_STABLECOINS:
        return STABLECOIN_BLOCK.format(symbol=report.token.symbol)
    if "freeze_authority" in codes:
        return "Buy disabled: freeze authority is set, so the owner can freeze your tokens and stop you selling."
    if "honeypot" in codes:
        return "Buy disabled: CoinGecko flags this token as a honeypot (buying works, selling may not)."
    if report.check is None:
        return "Buy disabled: no pool can buy this token back from you."
    if report.jupiter is None or report.jupiter.sell_usd is None:
        return "Buy disabled: Jupiter finds no route to sell it back."
    return None


def max_safe_usd(report: TradeCheckReport) -> float | None:
    c = report.check
    m = next((x for x in (c.max_safe if c else []) if x.max_loss_pct == SAFE_BUDGET_PCT), None)
    return m.sell_usd if m and m.sell_usd >= MIN_BUY_USD else None


def _buy_link(mint: str, usd: float, label: str) -> dict:
    return {"type": "transaction", "label": label, "href": f"/api/actions/buy/{mint}?usd={usd:.0f}"}


def intro_action(base_url: str, report: TradeCheckReport) -> dict:
    """GET: what the blink is, with a few buy sizes to try."""
    t = report.token
    block = buy_block_reason(report)
    safe = None if block else max_safe_usd(report)
    buy = [_buy_link(t.mint, safe, f"Buy max safe {_usd(safe)} (≤{SAFE_BUDGET_PCT:g}% round trip)")] if safe else []
    return {
        "type": "action",
        "icon": base_url + ICON_PATH,
        "title": f"Check before you buy {t.symbol}",
        "description": (
            f"What a buy really costs: the price you'd pay going in, what you'd get back selling right away, "
            f"and the risk flags. {t.symbol} trades at {_price(t.price_usd)} with "
            f"{_usd(t.exit_liquidity_usd)} of liquidity to sell into. {DISCLAIMER}"
        ),
        "label": "Check",
        "links": {"actions": [*_amount_actions(t.mint), *buy]},
        **({"error": {"message": block}} if block and t.mint != SOL_MINT else {}),
    }


def result_action(base_url: str, report: TradeCheckReport, usd: float) -> dict:
    """POST: the round trip for `usd`, as the next action shown in place."""
    t, c = report.token, report.check
    full = {
        "type": "external-link",
        "label": "Full check on TrueExit",
        "href": f"/api/actions/open/{t.mint}?usd={usd:g}",
    }
    if c is None:
        return {
            "type": "action",
            "icon": base_url + ICON_PATH,
            "title": f"{t.symbol}: no pool can sell this token back to you",
            "description": f"We found no pool against SOL, USDC or another priced token. {DISCLAIMER}",
            "label": "Check",
            "links": {"actions": [full]},
        }
    lines = [
        f"Round trip: −{c.round_trip_pct:.1f}% (range {_usd(c.sell_back_low_usd)}–{_usd(c.sell_back_high_usd)}, "
        f"{c.confidence} confidence).",
        f"Going in you lose {c.entry_loss_pct:.1f}%, coming out {c.exit_loss_pct:.1f}%.",
    ]
    j = report.jupiter
    if j and j.sell_usd is not None:
        where = {"inside": "inside our range", "below": "below our pool model, so the figure above is Jupiter's",
                 "above": "above our pool model; we keep the cautious figure"}.get(j.vs_range or "", "")
        lines.append(f"Jupiter's live quote for the same round trip: {_usd(j.sell_usd)}" + (f" ({where})." if where else "."))
    risky = [f.title for f in report.flags if f.severity in ("high", "medium")]
    if risky:
        lines.append("Flags: " + "; ".join(risky[:3]) + ("…" if len(risky) > 3 else "") + ".")
    safe = max_safe_usd(report)
    if safe:
        lines.append(f"Largest buy that keeps the round trip under {SAFE_BUDGET_PCT:g}%: {_usd(safe)}.")
    lines.append(DISCLAIMER)
    block = buy_block_reason(report)
    buy = [] if block or usd < MIN_BUY_USD else [_buy_link(t.mint, usd, f"Buy ${usd:,.0f} · −{c.round_trip_pct:.1f}% round trip")]
    return {
        "type": "action",
        "icon": base_url + ICON_PATH,
        "title": f"{_usd(usd)} into {t.symbol}: you'd get back {_usd(c.sell_back_usd)} selling right away",
        "description": " ".join(lines),
        "label": "Check",
        "links": {"actions": [*buy, full, *_amount_actions(t.mint)[-1:]]},
        **({"error": {"message": block}} if block and t.mint != SOL_MINT else {}),
    }


def transaction_response(transaction: str, message: str, next_href: str) -> dict:
    """ActionPostResponse with the unsigned swap; the client POSTs {account, signature} to next_href once confirmed."""
    return {"type": "transaction", "transaction": transaction, "message": message,
            "links": {"next": {"type": "post", "href": next_href}}}


def completed_action(
    base_url: str, mint: str, symbol: str, signature: str, status: str = "confirmed", side: str = "buy"
) -> dict:
    """Shown after the swap: its on-chain status, where to see it, and the exit check for the token."""
    done, nothing = ("Bought", "nothing was bought") if side == "buy" else ("Sold", "nothing was sold")
    title, said = {
        "confirmed": (f"{done} {symbol}", "Swap confirmed on Solana"),
        "failed": (f"The {symbol} swap failed", f"The swap failed on-chain (often slippage); {nothing}, only the network fee was paid"),
        "pending": (f"{symbol} swap sent", "Sent, but not confirmed yet; check its status"),
    }[status]
    return {
        "type": "completed",
        "icon": base_url + ICON_PATH,
        "title": title,
        "description": (
            f"{said}: https://solscan.io/tx/{signature} . "
            f"What it costs to get back out, at any size: {base_url}/token/{mint} . {DISCLAIMER}"
        ),
        "label": "Done",
    }


SELL_PARTS = (25, 50, 100)


def sell_intro_action(
    base_url: str, mint: str, symbol: str, price_usd: float | None, liquidity_usd: float, safe_usd: float | None,
    budget: float = SAFE_BUDGET_PCT,
) -> dict:
    """GET: sell your position, the max-safe size first. Sizes are resolved against the
    signer's balance on POST, since the blink doesn't know the wallet until then."""
    href = f"/api/actions/sell/{mint}"
    q = "" if budget == SAFE_BUDGET_PCT else f"&budget={budget:g}"
    safe_line = (
        f"Right now the largest sell that loses at most {budget:g}% to price impact and fees is about "
        f"{_usd(safe_usd)}; Sell max safe sells that much of your {symbol}, or all of it if you hold less."
        if safe_usd else f"No sell of {symbol} stays within {budget:g}% right now: every size moves the price more than that."
    )
    actions = [{"type": "transaction", "label": f"Sell max safe ({_usd(safe_usd)}, ≤{budget:g}%)", "href": f"{href}?part=safe{q}"}] if safe_usd else []
    actions += [{"type": "transaction", "label": "Sell all" if p == 100 else f"Sell {p}%", "href": f"{href}?part={p}"} for p in SELL_PARTS]
    return {
        "type": "action",
        "icon": base_url + ICON_PATH,
        "title": f"Sell {symbol} without overpaying the pool",
        "description": (
            f"{symbol} trades at {_price(price_usd)} with {_usd(liquidity_usd)} of liquidity to sell into. {safe_line} "
            f"Every button shows the exact amount and what you'd get before your wallet signs. Proceeds arrive as USDC. "
            f"Full exit report: {base_url}/token/{mint} . {DISCLAIMER}"
        ),
        "label": "Sell",
        "links": {"actions": actions},
    }


def post_response(next_action: dict) -> dict:
    """ActionPostResponse of type `post`: no transaction, show `next_action` inline."""
    return {"type": "post", "links": {"next": {"type": "inline", "action": next_action}}}


def error(message: str) -> dict:
    return {"message": message}
