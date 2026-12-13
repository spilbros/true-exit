"""resolve(): a pasted pool address (DexScreener, GeckoTerminal links) leads to the token it trades."""

import asyncio

import httpx

from app.services.token import pool_token, resolve

SOL = "So11111111111111111111111111111111111111112"
MINT = "5UUH9RTDiSpq6HKS6bp4NdU9PNJpXRXuiw6ShBTBhgH2"  # gitleaks:allow (public Solana mint address)
POOL = "4w2cysotX6czaUGmmWg13hDpY4QEMG2CzeKYEQyK9Ama"  # gitleaks:allow (public Solana pool address)


def pool(base: str, quote: str) -> dict:
    return {"relationships": {"base_token": {"data": {"id": f"solana_{base}"}},
                              "quote_token": {"data": {"id": f"solana_{quote}"}}}}


class FakeCG:
    def __init__(self, pools: dict[str, dict]):
        self.pools = pools

    async def token(self, mint: str) -> dict:
        if mint != MINT:
            req = httpx.Request("GET", "https://x")
            raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
        return {"symbol": "TROLL"}

    async def pools_multi(self, addresses: list[str]) -> list[dict]:
        return [self.pools[a] for a in addresses if a in self.pools]


def test_pool_token_takes_the_side_that_is_not_sol_or_usdc():
    assert pool_token(pool(MINT, SOL)) == MINT
    assert pool_token(pool(SOL, MINT)) == MINT
    assert pool_token(pool(MINT, POOL)) == MINT  # neither side is a quote asset: base


def test_pool_address_resolves_to_its_token():
    r = asyncio.run(resolve(FakeCG({POOL: pool(SOL, MINT)}), POOL))
    assert (r.kind, r.address, r.symbol, r.pool) == ("token", MINT, "TROLL", POOL)


def test_unknown_address_is_a_wallet():
    r = asyncio.run(resolve(FakeCG({}), POOL))
    assert (r.kind, r.address) == ("wallet", POOL)
