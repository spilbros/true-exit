"""Jupiter swap quotes: the reality check for the exit model.

Uses the free lite API (no key). A quote is what Jupiter's router would pay
right now for selling a token into USDC across all Solana DEXes.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from app.clients.sources import SourceLog

QUOTE_URL = "https://lite-api.jup.ag/swap/v1/quote"
SWAP_URL = "https://lite-api.jup.ag/swap/v1/swap"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
USDC_DECIMALS = 6  # USDT has 6 too


def settle_mint(mint: str) -> str:
    """The dollar the quote is taken in: USDC, or USDT when the token is USDC itself
    (a USDC -> USDC quote has no route). Both are counted at $1."""
    return USDT if mint == USDC else USDC


class JupiterClient:
    def __init__(self, *, concurrency: int = 3, timeout: float = 15.0) -> None:
        self._http = httpx.AsyncClient(timeout=timeout)
        self._sem = asyncio.Semaphore(concurrency)
        self.calls = 0
        self.log = SourceLog()  # evidence trail: every quote this client took

    async def __aenter__(self) -> JupiterClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def quote(
        self, input_mint: str, output_mint: str, raw: int, slippage_bps: int = 50
    ) -> tuple[dict | None, str | None]:
        """(Jupiter's quote response, None) or (None, Jupiter's errorCode / a local reason)."""
        if raw <= 0:
            return None, "ZERO_AMOUNT"
        async with self._sem:
            self.calls += 1
            params = {"inputMint": input_mint, "outputMint": output_mint, "amount": raw, "slippageBps": slippage_bps}
            try:
                r = await self._http.get(QUOTE_URL, params=params)
            except httpx.HTTPError:
                return None, "UNREACHABLE"
        self.log.jupiter(QUOTE_URL, params, fetched_at=time.time())
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200:
            return None, str(body.get("errorCode") or f"HTTP_{r.status_code}")
        return (body, None) if body.get("outAmount") else (None, "NO_OUT_AMOUNT")

    async def swap_transaction(self, quote: dict, user: str) -> str | None:
        """Unsigned swap transaction (base64, versioned) for `quote`, paid and signed by `user`."""
        async with self._sem:
            self.calls += 1
            try:
                r = await self._http.post(SWAP_URL, json={
                    "quoteResponse": quote, "userPublicKey": user,
                    "dynamicComputeUnitLimit": True, "prioritizationFeeLamports": "auto",
                })
                body = r.json()
            except (httpx.HTTPError, ValueError):
                return None
        return body.get("swapTransaction") if r.status_code == 200 else None

    async def _quote(self, input_mint: str, output_mint: str, raw: int) -> tuple[int | None, str | None]:
        """(outAmount, None) or (None, Jupiter's errorCode / a local reason)."""
        body, err = await self.quote(input_mint, output_mint, raw)
        return (int(body["outAmount"]), None) if body else (None, err)

    async def _out_amount(self, input_mint: str, output_mint: str, raw: int) -> int | None:
        return (await self._quote(input_mint, output_mint, raw))[0]

    async def sell_quote(self, mint: str, amount: float, decimals: int) -> tuple[float | None, str | None]:
        """USDC for selling `amount` tokens and, when there is none, Jupiter's error code
        (e.g. TOKEN_NOT_TRADABLE, NO_ROUTES_FOUND)."""
        out, err = await self._quote(mint, settle_mint(mint), int(amount * 10**decimals))
        return (out / 10**USDC_DECIMALS if out else None), err

    async def sell_quote_usd(self, mint: str, amount: float, decimals: int) -> float | None:
        """USDC received for selling `amount` tokens, or None if Jupiter has no route."""
        out = await self._out_amount(mint, settle_mint(mint), int(amount * 10**decimals))
        return out / 10**USDC_DECIMALS if out else None

    async def buy_quote_tokens(self, mint: str, usd: float, decimals: int) -> float | None:
        """Tokens received for `usd` USDC, or None if Jupiter has no route."""
        out = await self._out_amount(settle_mint(mint), mint, int(usd * 10**USDC_DECIMALS))
        return out / 10**decimals if out else None
