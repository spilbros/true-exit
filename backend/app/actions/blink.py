"""Solana Actions (Blink) payloads for the pre-trade check: "Check before you buy".

Pure functions over a TradeCheckReport, no I/O. The blink never builds a
transaction: buttons POST back here and get the result as an inline next action
(spec v2 `post` response), plus an external link to the full report.
Spec: solana-developers/solana-actions, packages/actions-spec (v2).
"""

from __future__ import annotations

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
    return "$" + f"{v:.4g}"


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


def intro_action(base_url: str, report: TradeCheckReport) -> dict:
    """GET: what the blink is, with a few buy sizes to try."""
    t = report.token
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
        "links": {"actions": _amount_actions(t.mint)},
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
    lines.append(DISCLAIMER)
    return {
        "type": "action",
        "icon": base_url + ICON_PATH,
        "title": f"{_usd(usd)} into {t.symbol}: you'd get back {_usd(c.sell_back_usd)} selling right away",
        "description": " ".join(lines),
        "label": "Check",
        "links": {"actions": [full, *_amount_actions(t.mint)[-1:]]},
    }


def post_response(next_action: dict) -> dict:
    """ActionPostResponse of type `post`: no transaction, show `next_action` inline."""
    return {"type": "post", "links": {"next": {"type": "inline", "action": next_action}}}


def error(message: str) -> dict:
    return {"message": message}
