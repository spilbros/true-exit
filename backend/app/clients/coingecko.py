"""Async CoinGecko onchain (GeckoTerminal) API client with a call counter.

Only endpoints verified against live responses are wrapped here.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

BASE_URL = "https://pro-api.coingecko.com/api/v3/onchain"
NETWORK = "solana"
POOLS_MULTI_MAX = 30  # addresses per /pools/multi call


class CoinGeckoClient:
    def __init__(self, api_key: str, *, concurrency: int = 8, timeout: float = 20.0) -> None:
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"x-cg-pro-api-key": api_key, "accept": "application/json"},
            timeout=timeout,
        )
        self._sem = asyncio.Semaphore(concurrency)
        self.calls = 0

    async def __aenter__(self) -> CoinGeckoClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict:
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
            return r.json()
        raise RuntimeError("unreachable")

    async def token(self, mint: str) -> dict:
        """Token attributes: symbol, decimals, price_usd, total_reserve_in_usd, ..."""
        d = await self._get(f"/networks/{NETWORK}/tokens/{mint}")
        return d["data"]["attributes"]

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

    async def top_holders(self, mint: str) -> list[dict]:
        d = await self._get(f"/networks/{NETWORK}/tokens/{mint}/top_holders")
        return d["data"]["attributes"]["holders"]

    async def trending_pools(self, page: int = 1) -> list[dict]:
        d = await self._get(f"/networks/{NETWORK}/trending_pools", params={"page": page})
        return d["data"]
