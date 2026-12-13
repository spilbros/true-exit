"""USDC/USDT pools come from their partners' lists: CoinGecko's own list is flooded with fakes."""

import asyncio

from app.core.pools import SOL, USDC, USDT
from app.services.liquidity import pool_listing

JUNK = "8LFDt4QqGCeXJ85uGbatkhrbQYAHZXao9vtGRjZpyXLM"


def pool(address: str, base: str, quote: str) -> dict:
    return {"attributes": {"address": address},
            "relationships": {"base_token": {"data": {"id": f"solana_{base}"}},
                              "quote_token": {"data": {"id": f"solana_{quote}"}},
                              "dex": {"data": {"id": "orca"}}}}


class FakeCG:
    def __init__(self, lists):
        self.lists = lists

    async def token_pools(self, mint):
        return self.lists[mint]


def test_stablecoin_pools_come_from_partner_lists_and_skip_fake_pairs():
    sol_usdc = pool("SoLUsdc1111111111111111111111111111111111111", SOL, USDC)
    usdc_usdt = pool("UsdcUsdt111111111111111111111111111111111111", USDC, USDT)
    fake = pool("Fake1111111111111111111111111111111111111111", JUNK, USDC)
    cg = FakeCG({USDC: [fake], SOL: [sol_usdc, pool("SoLJunk11111111111111111111111111111111111", SOL, JUNK)],
                 USDT: [usdc_usdt, sol_usdc]})
    got = [p["attributes"]["address"] for p in asyncio.run(pool_listing(cg, USDC))]
    assert got == [sol_usdc["attributes"]["address"], usdc_usdt["attributes"]["address"]]


def test_other_tokens_use_their_own_list():
    own = [pool("Own11111111111111111111111111111111111111111", JUNK, SOL)]
    assert asyncio.run(pool_listing(FakeCG({JUNK: own}), JUNK)) == own
