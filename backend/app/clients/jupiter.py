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

    async def _quote(self, input_mint: str, output_mint: str, raw: int) -> tuple[int | None, str | None]:
        """(outAmount, None) or (None, Jupiter's errorCode / a local reason)."""
        if raw <= 0:
            return None, "ZERO_AMOUNT"
        async with self._sem:
            self.calls += 1
            try:
                r = await self._http.get(
                    QUOTE_URL,
                    params={"inputMint": input_mint, "outputMint": output_mint, "amount": raw, "slippageBps": 50},
                )
            except httpx.HTTPError:
                return None, "UNREACHABLE"
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200:
            return None, str(body.get("errorCode") or f"HTTP_{r.status_code}")
        out = body.get("outAmount")
        return (int(out), None) if out else (None, "NO_OUT_AMOUNT")

    async def _out_amount(self, input_mint: str, output_mint: str, raw: int) -> int | None:
        return (await self._quote(input_mint, output_mint, raw))[0]

    async def sell_quote(self, mint: str, amount: float, decimals: int) -> tuple[float | None, str | None]:
        """USDC for selling `amount` tokens and, when there is none, Jupiter's error code
        (e.g. TOKEN_NOT_TRADABLE, NO_ROUTES_FOUND)."""
        out, err = await self._quote(mint, USDC, int(amount * 10**decimals))
        return (out / 10**USDC_DECIMALS if out else None), err

    async def sell_quote_usd(self, mint: str, amount: float, decimals: int) -> float | None:
        """USDC received for selling `amount` tokens, or None if Jupiter has no route."""
        out = await self._out_amount(mint, USDC, int(amount * 10**decimals))
        return out / 10**USDC_DECIMALS if out else None

    async def buy_quote_tokens(self, mint: str, usd: float, decimals: int) -> float | None:
        """Tokens received for `usd` USDC, or None if Jupiter has no route."""
        out = await self._out_amount(USDC, mint, int(usd * 10**USDC_DECIMALS))
        return out / 10**decimals if out else None
