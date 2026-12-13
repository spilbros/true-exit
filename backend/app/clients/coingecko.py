"""Async CoinGecko onchain (GeckoTerminal) API client with a TTL cache and call counters.

Only endpoints verified against live responses are wrapped here. `calls` counts
requests that reached CoinGecko, `cache_hits` those answered from the cache; use
one client per user request to log the cost of that request.
"""

from __future__ import annotations

import asyncio
import html
import time
from typing import Any

import httpx

from app.clients.cache import TTLCache, cache_key
from app.clients.sources import SourceLog

BASE_URL = "https://pro-api.coingecko.com/api/v3/onchain"
SIMPLE_TOKEN_PRICE_URL = "https://pro-api.coingecko.com/api/v3/simple/token_price/solana"  # absolute: not onchain
NETWORK = "solana"
POOLS_MULTI_MAX = 30  # addresses per /pools/multi call
TOKENS_MULTI_MAX = 30  # addresses per /tokens/multi call (Analyst allows 50)
TOP_HOLDERS_MAX = 40  # Solana limit for /top_holders

# Cache lifetimes in seconds. Prices and pool balances move fast; token security
# data (authorities, holder distribution) is refreshed by CoinGecko about daily.
TTL_MARKET = 60
TTL_PAIR_PRICES = 30  # CoinGecko refreshes simple prices every 20 s on paid plans
TTL_HOLDERS = 30 * 60
TTL_TOKEN_INFO = 6 * 3600
TTL_LIQUIDITY_EVENTS = 10 * 60
TTL_SEARCH = 10 * 60
TTL_PAST_TRADES = 7 * 24 * 3600  # a closed time window of trades never changes
TRADES_PER_PAGE = 300  # max for the trades endpoints


# Text fields CoinGecko returns HTML-escaped ("S&amp;P"); the UI escapes on output itself.
TEXT_KEYS = frozenset({"name", "symbol"})


def unescape_text(data: Any) -> Any:
    """Decode HTML entities in every name/symbol field of a response, at any depth."""
    if isinstance(data, dict):
        return {k: html.unescape(v) if k in TEXT_KEYS and isinstance(v, str) else unescape_text(v)
                for k, v in data.items()}
    if isinstance(data, list):
        return [unescape_text(v) for v in data]
    return data


class NotTracked(Exception):
    """CoinGecko does not track this data for the pool's DEX (HTTP 400)."""


class CoinGeckoClient:
    def __init__(
        self,
        api_key: str,
        *,
        cache: TTLCache | None = None,
        concurrency: int = 8,
        timeout: float = 20.0,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"x-cg-pro-api-key": api_key, "accept": "application/json"},
            timeout=timeout,
        )
        self._sem = asyncio.Semaphore(concurrency)
        self._cache = cache
        self.calls = 0
        self.cache_hits = 0
        self.log = SourceLog()  # evidence trail: every response this client used

    async def __aenter__(self) -> CoinGeckoClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None, *, ttl: float = TTL_MARKET) -> dict:
        key = cache_key(path, params)
        if self._cache is not None:
            hit = self._cache.get_entry(key)
            if hit is not None:
                self.cache_hits += 1
                self.log.coingecko(BASE_URL, path, params, fetched_at=hit[1] - ttl, cached=True)
                return hit[0]
        data = await self._fetch(path, params)
        self.log.coingecko(BASE_URL, path, params, fetched_at=time.time(), cached=False)
        if self._cache is not None:
            self._cache.set(key, data, ttl)
        return data

    async def _fetch(self, path: str, params: dict[str, Any] | None) -> dict:
        delay = 1.0
        for attempt in range(4):
            async with self._sem:
                self.calls += 1
                r = await self._http.get(path, params=params)
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == 3:
                    r.raise_for_status()
                await asyncio.sleep(delay)
                delay *= 2
                continue
            r.raise_for_status()
            return unescape_text(r.json())
        raise RuntimeError("unreachable")

    async def token(self, mint: str) -> dict:
        """Token attributes: symbol, decimals, price_usd, total_reserve_in_usd, ..."""
        d = await self._get(f"/networks/{NETWORK}/tokens/{mint}")
        return d["data"]["attributes"]

    async def tokens_multi(self, mints: list[str]) -> dict[str, dict]:
        """Token attributes per mint from /tokens/multi (30 per call)."""
        out: dict[str, dict] = {}
        for i in range(0, len(mints), TOKENS_MULTI_MAX):
            chunk = mints[i : i + TOKENS_MULTI_MAX]
            d = await self._get(f"/networks/{NETWORK}/tokens/multi/{','.join(chunk)}")
            for t in d.get("data") or []:
                a = t.get("attributes") or {}
                if a.get("address"):
                    out[a["address"]] = a
        return out

    async def tokens_liquidity(self, mints: list[str]) -> dict[str, float]:
        """total_reserve_in_usd per mint from /tokens/multi."""
        return {m: float(a.get("total_reserve_in_usd") or 0) for m, a in (await self.tokens_multi(mints)).items()}

    async def wallet_trades(self, wallet: str, start: int, end: int, *, max_pages: int = 4) -> list[dict]:
        """The wallet's swaps between two unix times (at most 30 days apart), newest first.
        Each leg of a routed swap is its own trade, sharing the tx_hash."""
        out: list[dict] = []
        cursor = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"from": start, "to": end, "per_page": TRADES_PER_PAGE}
            if cursor:
                params["cursor"] = cursor
            d = await self._get(f"/networks/{NETWORK}/wallets/{wallet}/trades", params=params)
            out.extend(d.get("data") or [])
            cursor = (d.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        return out

    async def pool_trades_range(self, pool: str, start: int, end: int) -> list[dict]:
        """A pool's trades between two unix times, newest first (one page of 300).
        A window in the past never changes, so it is cached for days."""
        d = await self._get(
            f"/networks/{NETWORK}/pools/{pool}/trades/range",
            params={"from": start, "to": end, "per_page": TRADES_PER_PAGE},
            ttl=TTL_PAST_TRADES,
        )
        return d.get("data") or []

    async def token_prices(self, mints: list[str]) -> dict[str, float]:
        """Aggregated USD price per mint (/simple/token_price, CoinGecko's cross-market
        average). Used for the pair tokens (SOL, USDC, ...): pool snapshots and the
        onchain price endpoint can trail the market by ~0.5-4% for SOL itself."""
        if not mints:
            return {}
        d = await self._get(
            SIMPLE_TOKEN_PRICE_URL,
            params={"contract_addresses": ",".join(sorted(mints)), "vs_currencies": "usd"},
            ttl=TTL_PAIR_PRICES,
        )
        out = {}
        for m, v in d.items():
            usd = (v or {}).get("usd") if isinstance(v, dict) else None
            if isinstance(usd, (int, float)) and usd > 0:
                out[m] = float(usd)
        return out

    async def token_pools(self, mint: str) -> list[dict]:
        """Pools trading the token (no balances; use pools_multi for those)."""
        d = await self._get(f"/networks/{NETWORK}/tokens/{mint}/pools")
        return d["data"]

    async def pools_multi(self, addresses: list[str]) -> list[dict]:
        """Pool details including token balances (include_composition)."""
        out: list[dict] = []
        for i in range(0, len(addresses), POOLS_MULTI_MAX):
            chunk = addresses[i : i + POOLS_MULTI_MAX]
            d = await self._get(
                f"/networks/{NETWORK}/pools/multi/{','.join(chunk)}",
                params={"include": "dex", "include_composition": "true"},
            )
            out.extend(d["data"])
        return out

    async def wallet_balances(self, wallet: str, *, per_page: int = 50, page: int = 1) -> dict:
        """Wallet holdings sorted by USD value, descending."""
        d = await self._get(
            f"/wallets/{wallet}/balances",
            params={"networks": NETWORK, "per_page": per_page, "page": page},
        )
        return d["data"]["attributes"]

    async def token_info(self, mint: str) -> dict:
        """Security and holder data: mint_authority, freeze_authority ("yes"/"no"),
        holders.count / distribution_percentage (includes LP accounts), is_honeypot,
        developer_holding_percentage, gt_score."""
        d = await self._get(f"/networks/{NETWORK}/tokens/{mint}/info", ttl=TTL_TOKEN_INFO)
        return d["data"]["attributes"]

    async def top_holders(self, mint: str, holders: int = TOP_HOLDERS_MAX) -> list[dict]:
        """Largest holders: rank, address, label (e.g. "LP" or None), amount, percentage, value."""
        d = await self._get(
            f"/networks/{NETWORK}/tokens/{mint}/top_holders", params={"holders": holders}, ttl=TTL_HOLDERS
        )
        return d["data"]["attributes"]["holders"]

    async def liquidity_events(self, pool: str, per_page: int = 50) -> list[dict]:
        """Recent add/remove liquidity events, newest first.

        On Solana CoinGecko tracks these for pumpswap pools only; other DEXes
        answer HTTP 400, raised here as NotTracked.
        """
        try:
            d = await self._get(
                f"/networks/{NETWORK}/pools/{pool}/liquidity_events",
                params={"per_page": per_page},
                ttl=TTL_LIQUIDITY_EVENTS,
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                raise NotTracked(pool) from e
            raise
        return d["data"]

    async def search_pools(self, query: str) -> dict:
        """Pools whose token name, symbol or address matches `query`, with both tokens included."""
        return await self._get(
            "/search/pools",
            params={"query": query, "network": NETWORK, "include": "base_token,quote_token"},
            ttl=TTL_SEARCH,
        )

    async def trending_pools(self, page: int = 1) -> list[dict]:
        d = await self._get(f"/networks/{NETWORK}/trending_pools", params={"page": page})
        return d["data"]
