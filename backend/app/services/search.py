"""Symbol search. Symbols aren't unique on Solana (anyone can mint another "BONK"), so we
return every matching token ranked by 24h volume, never pick one silently."""

from __future__ import annotations

from app.clients.coingecko import CoinGeckoClient
from app.schemas import SearchHit, SearchResults

MAX_HITS = 5


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def rank_tokens(query: str, body: dict, limit: int = MAX_HITS) -> list[SearchHit]:
    """Tokens from /onchain/search/pools whose symbol or name contains `query`, summed over
    their pools. Ranked by 24h volume, not liquidity: copycat tokens often sit in one big
    idle pool (a fake "Bonk" with $1.7M locked and $1 traded a day)."""
    q = query.strip().lower()
    tokens = {i["id"]: i.get("attributes") or {} for i in body.get("included") or []}
    agg: dict[str, dict] = {}
    for p in body.get("data") or []:
        a = p.get("attributes") or {}
        rel = p.get("relationships") or {}
        for side in ("base_token", "quote_token"):
            t = tokens.get(((rel.get(side) or {}).get("data") or {}).get("id"))
            if not t or not t.get("address"):
                continue
            sym, name = (t.get("symbol") or ""), (t.get("name") or "")
            if q not in sym.lower() and q not in name.lower():
                continue
            h = agg.setdefault(t["address"], {"symbol": sym, "name": name, "liq": 0.0, "vol": 0.0, "pools": 0})
            # A pool's reserve covers both sides; count half for the matched token.
            h["liq"] += _f(a.get("reserve_in_usd")) / 2
            h["vol"] += _f((a.get("volume_usd") or {}).get("h24"))
            h["pools"] += 1
    # Exact symbol matches first, but only while they actually trade (>= $1K a day).
    ranked = sorted(
        agg.items(),
        key=lambda kv: (not (kv[1]["symbol"].lower() == q and kv[1]["vol"] >= 1000), -kv[1]["vol"], -kv[1]["liq"]),
    )
    top = ranked[0][1] if ranked else None
    return [
        SearchHit(mint=m, symbol=h["symbol"], name=h["name"], liquidity_usd=round(h["liq"], 2),
                  volume_24h_usd=round(h["vol"], 2), pools=h["pools"],
                  liquidity_suspect=_suspect(h, top))
        for m, h in ranked[:limit]
    ]


def _suspect(h: dict, top: dict | None) -> bool:
    """Reported liquidity that trading doesn't back: 10x the most traded match's while
    trading less, or over 1,000x its own day's volume (13 Dec 2026, "SOL" search: copies
    claiming $0.5-1.1B in one pool each, next to real wSOL's $17M)."""
    if h["liq"] < SUSPECT_MIN_USD:
        return False
    over_top = top is not None and h is not top and h["liq"] > 10 * top["liq"] and h["vol"] < top["vol"]
    return over_top or h["liq"] > 1_000 * max(h["vol"], 1.0)


SUSPECT_MIN_USD = 1_000_000


async def search(cg: CoinGeckoClient, query: str) -> SearchResults:
    return SearchResults(query=query, hits=rank_tokens(query, await cg.search_pools(query)))
