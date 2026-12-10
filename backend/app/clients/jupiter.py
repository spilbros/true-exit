"""Jupiter swap quotes: the reality check for the exit model.

Uses the free lite API (no key). A quote is what Jupiter's router would pay
right now for selling a token into USDC across all Solana DEXes.
"""

from __future__ import annotations

import asyncio

import httpx

QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDC_DECIMALS = 6


class JupiterClient:
    def __init__(self, *, concurrency: int = 3, timeout: float = 15.0) -> None:
        self._http = httpx.AsyncClient(timeout=timeout)
        self._sem = asyncio.Semaphore(concurrency)
        self.calls = 0

    async def __aenter__(self) -> JupiterClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def sell_quote_usd(self, mint: str, amount: float, decimals: int) -> float | None:
        """USDC received for selling `amount` tokens, or None if Jupiter has no route."""
        raw = int(amount * 10**decimals)
        if raw <= 0:
            return None
        async with self._sem:
            self.calls += 1
            try:
                r = await self._http.get(
                    QUOTE_URL,
                    params={"inputMint": mint, "outputMint": USDC, "amount": raw, "slippageBps": 50},
                )
            except httpx.HTTPError:
                return None
        if r.status_code != 200:
            return None
        out = r.json().get("outAmount")
        return int(out) / 10**USDC_DECIMALS if out else None
