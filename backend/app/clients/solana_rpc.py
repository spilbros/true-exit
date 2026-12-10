"""Solana JSON-RPC: on-chain facts CoinGecko doesn't carry.

Today: the Token-2022 transfer fee of a mint. A token with a transfer fee keeps
a share of every transfer, so a seller's pool receives less than they send; the
exit model has to charge it on top of the pool fee.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from app.clients.cache import TTLCache

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
TTL_MINT = 6 * 3600  # fee config rarely changes; a scheduled change is announced epochs ahead
TTL_EPOCH = 600


@dataclass(frozen=True)
class TransferFee:
    bps: int  # basis points kept from every transfer, 0 if none
    adjustable: bool  # a fee-config authority exists and can change the rate

    @property
    def rate(self) -> float:
        return self.bps / 10_000


def parse_transfer_fee(mint_info: dict, epoch: int) -> TransferFee:
    """Fee in force at `epoch` from a jsonParsed mint account's `info`.

    The newer fee applies from its epoch on; before that the older one does.
    `maximumFee` (a per-transfer cap in raw units) is ignored: on the tokens we
    checked it is larger than the whole supply.
    """
    for ext in mint_info.get("extensions") or []:
        if ext.get("extension") != "transferFeeConfig":
            continue
        st = ext.get("state") or {}
        newer, older = st.get("newerTransferFee") or {}, st.get("olderTransferFee") or {}
        current = newer if epoch >= int(newer.get("epoch") or 0) else older
        return TransferFee(int(current.get("transferFeeBasisPoints") or 0), bool(st.get("transferFeeConfigAuthority")))
    return TransferFee(0, False)


class SolanaRPC:
    def __init__(self, url: str = PUBLIC_RPC, *, cache: TTLCache | None = None, concurrency: int = 4) -> None:
        self._url = url
        self._http = httpx.AsyncClient(timeout=10.0)
        self._sem = asyncio.Semaphore(concurrency)
        self._cache = cache
        self.calls = 0

    async def __aenter__(self) -> SolanaRPC:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def _call(self, method: str, params: list) -> dict | None:
        async with self._sem:
            self.calls += 1
            r = await self._http.post(self._url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        r.raise_for_status()
        return r.json().get("result")

    async def _cached(self, key: str, ttl: float, fetch):
        if self._cache is not None:
            hit = self._cache.get(key)
            if hit is not None:
                return hit
        value = await fetch()
        if self._cache is not None and value is not None:
            self._cache.set(key, value, ttl)
        return value

    async def epoch(self) -> int:
        async def fetch():
            return (await self._call("getEpochInfo", []))["epoch"]
        return int(await self._cached("rpc:epoch", TTL_EPOCH, fetch))

    async def transfer_fee(self, mint: str) -> TransferFee | None:
        """Transfer fee in force now, or None if the RPC could not be read."""
        try:
            async def fetch():
                value = (await self._call("getAccountInfo", [mint, {"encoding": "jsonParsed"}]) or {}).get("value")
                parsed = ((value or {}).get("data") or {}).get("parsed") if isinstance((value or {}).get("data"), dict) else None
                return (parsed or {}).get("info") or {}
            info = await self._cached(f"rpc:mint:{mint}", TTL_MINT, fetch)
            return parse_transfer_fee(info, await self.epoch())
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None
