"""Solana JSON-RPC: on-chain facts CoinGecko doesn't carry, or carries late.

- The Token-2022 transfer fee of a mint. A token with a transfer fee keeps a share
  of every transfer, so a seller's pool receives less than they send.
- Live reserves of constant-product pools (Raydium AMM v4 and CPMM, PumpSwap), read from
  their vault accounts. With x*y=k these give Jupiter's quote for a single-pool
  route to the last digit (MAX, NAI: 10 Dec 2026), while CoinGecko's price for the
  same tokens ran 2.5-3.8% high.
- Concentrated-liquidity pools (Orca Whirlpool, Raydium CLMM): fee rate, active
  liquidity L and sqrt price, which give the pool's depth around the current price.
  Meteora DLMM: fee rate only (its depth lives in separate bin-array accounts).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import math
import struct
from dataclasses import dataclass

import httpx

from app.clients.cache import TTLCache

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
TTL_MINT = 6 * 3600  # fee config rarely changes; a scheduled change is announced epochs ahead
TTL_EPOCH = 600
TTL_RESERVES = 15  # a pool moves with every trade; a few seconds keeps one report consistent

RAYDIUM_AMM_V4 = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
RAYDIUM_CPMM = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
CPMM_FEE_DENOMINATOR = 1_000_000
ORCA_WHIRLPOOL = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
RAYDIUM_CLMM = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"
METEORA_DLMM = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
CLMM_FEE_DENOMINATOR = 1_000_000
DLMM_FEE_PRECISION = 1_000_000_000
DLMM_MAX_FEE = 0.10
Q64 = 2.0 ** 64
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + _B58.index(c)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + body


# ed25519 field and curve constant, for the on-curve test PDAs must fail.
_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def _on_curve(b: bytes) -> bool:
    """Whether 32 bytes decode to a point on ed25519 (RFC 8032 5.1.3)."""
    y = int.from_bytes(b, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    u, v = (y * y - 1) % _P, (_D * y * y + 1) % _P
    x2 = u * pow(v, _P - 2, _P) % _P
    if x2 == 0:
        return not (b[31] >> 7)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    return (x * x - x2) % _P == 0


def find_program_address(seeds: list[bytes], program_id: str) -> str:
    """Solana PDA: the first bump from 255 down whose hash is off the curve."""
    prog = b58decode(program_id)
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + prog + b"ProgramDerivedAddress").digest()
        if not _on_curve(h):
            return b58encode(h)
    raise ValueError("no PDA")


DLMM_BINS_PER_ARRAY = 70
DLMM_BIN_SIZE = 144  # amount_x u64, amount_y u64, then price, liquidity, fee and limit-order fields
DLMM_BINS_OFFSET = 56  # BinArray: discriminator, index i64, version, padding, lb_pair
DLMM_MAX_ARRAYS_EACH_SIDE = 6


def dlmm_bin_arrays(lb_pair: str, active_id: int, bin_step: int) -> list[str]:
    """BinArray accounts around the active bin: enough to cover a ~60% price move each
    way, at most DLMM_MAX_ARRAYS_EACH_SIDE (70 bins each) per side."""
    bins_needed = 0.92 / math.log1p(bin_step / 10_000)  # ln(1 / 0.4)
    k = max(1, min(DLMM_MAX_ARRAYS_EACH_SIDE, math.ceil(bins_needed / DLMM_BINS_PER_ARRAY)))
    center = active_id // DLMM_BINS_PER_ARRAY  # floor division, as the program does for negative ids
    pair = b58decode(lb_pair)
    return [find_program_address([b"bin_array", pair, struct.pack("<q", i)], METEORA_DLMM)
            for i in range(center - k, center + k + 1)]


def parse_dlmm_bins(arrays: list[bytes], active_id: int, bin_step: int, base_decimals: int,
                    quote_decimals: int) -> tuple[list[list[float]], int]:
    """Non-empty bins, lowest price first, as [price quote-per-base, base, quote] in token
    units, and the index of the active bin in that list (kept even when empty)."""
    found: dict[int, tuple[int, int]] = {}
    for data in arrays:
        if len(data) < DLMM_BINS_OFFSET + DLMM_BINS_PER_ARRAY * DLMM_BIN_SIZE:
            continue
        index, = struct.unpack_from("<q", data, 8)
        for i in range(DLMM_BINS_PER_ARRAY):
            x, y = struct.unpack_from("<QQ", data, DLMM_BINS_OFFSET + i * DLMM_BIN_SIZE)
            if x or y:
                found[index * DLMM_BINS_PER_ARRAY + i] = (x, y)
    found.setdefault(active_id, (0, 0))
    step = 1 + bin_step / 10_000
    scale = 10 ** (base_decimals - quote_decimals)
    ids = sorted(found)
    bins = [[step ** i * scale, found[i][0] / 10 ** base_decimals, found[i][1] / 10 ** quote_decimals] for i in ids]
    return bins, ids.index(active_id)


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + out


@dataclass(frozen=True)
class PoolLayout:
    """Where a pool program keeps its vaults (and, for Raydium, its fee and pending PnL)."""
    program: str
    base_mint: str
    quote_mint: str
    base_vault: str
    quote_vault: str
    fee: float | None = None  # None: program has no fee field we read (PumpSwap: tiers, see core/pools)
    base_pending: int = 0  # raw units in the vault that are not liquidity (negative: virtual liquidity)
    quote_pending: int = 0
    pump_canonical: bool = False  # PumpSwap pool with a coin creator: a pump.fun graduate, tiered fees
    fee_config: str | None = None  # account holding the fee rate (Raydium CPMM / CLMM AmmConfig)
    creator_fee_enabled: bool = False
    liquidity: int = 0  # concentrated pools: active liquidity L (raw)
    sqrt_price: float = 0.0  # concentrated pools: sqrt(raw quote per raw base)
    active_id: int | None = None  # Meteora DLMM: active bin and bin step (basis points)
    bin_step: int = 0


def parse_cpmm_config(data: bytes, creator_fee_enabled: bool) -> float | None:
    """Swap fee of a Raydium CPMM AmmConfig: trade_fee_rate (u64 at 12), plus
    creator_fee_rate (u64 at 108) when the pool charges it; rates are per 1,000,000.
    (raydium-io/raydium-cp-swap states/config.rs; curve/calculator.rs swap_base_input.)"""
    if len(data) < 116:
        return None
    rate = struct.unpack_from("<Q", data, 12)[0]
    if creator_fee_enabled:
        rate += struct.unpack_from("<Q", data, 108)[0]
    return rate / CPMM_FEE_DENOMINATOR


def parse_clmm_config(data: bytes) -> float | None:
    """Swap fee of a Raydium CLMM AmmConfig: trade_fee_rate (u32 at 47) per 1,000,000
    (raydium-io/raydium-clmm states/config.rs: bump, index u16, owner, protocol_fee_rate u32)."""
    if len(data) < 51:
        return None
    return struct.unpack_from("<I", data, 47)[0] / CLMM_FEE_DENOMINATOR


def config_fee(owner: str, data: bytes, creator_fee_enabled: bool) -> float | None:
    if owner == RAYDIUM_CLMM:
        return parse_clmm_config(data)
    return parse_cpmm_config(data, creator_fee_enabled)


def dlmm_fee(data: bytes) -> float:
    """Meteora DLMM LbPair fee: base fee base_factor * bin_step * 10 * 10^power plus the
    variable fee ((volatility_accumulator * bin_step)^2 * variable_fee_control, rounded up
    over 1e11), both per 1e9, capped at 10% (MeteoraAg/dlmm-sdk lb_pair state, fee math)."""
    base_factor, = struct.unpack_from("<H", data, 8)
    variable_fee_control, = struct.unpack_from("<I", data, 16)
    power = data[34]  # base_fee_power_factor (StaticParameters at 8, field at +26)
    volatility, = struct.unpack_from("<I", data, 40)
    bin_step, = struct.unpack_from("<H", data, 80)
    base = base_factor * bin_step * 10 * 10 ** power
    variable = ((volatility * bin_step) ** 2 * variable_fee_control + 99_999_999_999) // 100_000_000_000
    return min((base + variable) / DLMM_FEE_PRECISION, DLMM_MAX_FEE)


def parse_pool_account(owner: str, data: bytes) -> PoolLayout | None:
    """Vault and mint addresses of a constant-product pool account, or None for other programs.

    Raydium AMM v4 (LIQUIDITY_STATE_LAYOUT_V4): swap fee num/den at 176/184, need-take-PnL
    at 192/200, vaults at 336/368, mints at 400/432.
    PumpSwap (Anchor `Pool`): 8-byte discriminator, bump u8, index u16, creator, then
    base mint 43, quote mint 75, LP mint 107, base vault 139, quote vault 171,
    virtual quote reserves (i128) 245 (pump-fun/pump-public-docs idl/pump_amm.json).
    Raydium CPMM (Anchor `PoolState`, raydium-cp-swap states/pool.rs): amm_config 8,
    vault0 72, vault1 104, mint0 168, mint1 200, then protocol/fund fees per token
    (u64) at 341/349 and 357/365, enable_creator_fee 390, creator fees 397/405. The
    swap curve runs on vault minus all three fee buckets (vault_amount_without_fee).
    Orca Whirlpool (orca-so/whirlpools state/whirlpool.rs): tick_spacing u16 41,
    fee_rate u16 45 (per 1e6), liquidity u128 49, sqrt_price u128 (Q64.64) 65,
    mint A 101, vault A 133, mint B 181, vault B 213.
    Raydium CLMM (raydium-io/raydium-clmm states/pool.rs): amm_config 9, mint0 73,
    mint1 105, vault0 137, vault1 169, liquidity u128 237, sqrt_price_x64 253.
    Meteora DLMM (LbPair): fee parameters (see dlmm_fee), token X mint 88, Y mint 120,
    reserve X 152, reserve Y 184.
    Checked on live BONK pools, 11 Dec 2026: mints and vaults match, fee rates 0.05%
    and 1% (Whirlpool), 0.25% (CLMM), 0.20% (DLMM).
    """
    key = lambda o: b58encode(data[o:o + 32])
    u64 = lambda o: struct.unpack_from("<Q", data, o)[0]
    if owner == RAYDIUM_AMM_V4 and len(data) >= 464:
        den = u64(184)
        return PoolLayout(owner, key(400), key(432), key(336), key(368),
                          fee=u64(176) / den if den else None, base_pending=u64(192), quote_pending=u64(200))
    if owner == PUMPSWAP and len(data) >= 203:
        # virtual_quote_reserves (i128 at 245, after lp_supply, coin_creator and two
        # flags): pump's docs say quotes must use quote vault + this; 0 on legacy pools.
        virtual = int.from_bytes(data[245:261], "little", signed=True) if len(data) >= 261 else 0
        canonical = len(data) >= 243 and any(data[211:243])  # coin_creator set
        return PoolLayout(owner, key(43), key(75), key(139), key(171), quote_pending=-virtual,
                          pump_canonical=canonical)
    if owner == RAYDIUM_CPMM and len(data) >= 413:
        return PoolLayout(owner, key(168), key(200), key(72), key(104),
                          base_pending=u64(341) + u64(357) + u64(397),
                          quote_pending=u64(349) + u64(365) + u64(405),
                          fee_config=key(8), creator_fee_enabled=bool(data[390]))
    u128 = lambda o: int.from_bytes(data[o:o + 16], "little")
    if owner == ORCA_WHIRLPOOL and len(data) >= 245:
        return PoolLayout(owner, key(101), key(181), key(133), key(213),
                          fee=struct.unpack_from("<H", data, 45)[0] / CLMM_FEE_DENOMINATOR,
                          liquidity=u128(49), sqrt_price=u128(65) / Q64)
    if owner == RAYDIUM_CLMM and len(data) >= 269:
        return PoolLayout(owner, key(73), key(105), key(137), key(169), fee_config=key(9),
                          liquidity=u128(237), sqrt_price=u128(253) / Q64)
    if owner == METEORA_DLMM and len(data) >= 216:
        active_id, = struct.unpack_from("<i", data, 76)
        bin_step, = struct.unpack_from("<H", data, 80)
        return PoolLayout(owner, key(88), key(120), key(152), key(184), fee=dlmm_fee(data),
                          active_id=active_id, bin_step=bin_step)
    return None


@dataclass(frozen=True)
class Reserves:
    base_mint: str
    quote_mint: str
    base: float  # token units, decimals applied
    quote: float
    fee: float | None
    program: str
    pump_canonical: bool = False
    # Concentrated pools with active liquidity: the virtual constant-product reserves
    # that L and sqrt price imply at the current price (x = L/sqrtP, y = L*sqrtP).
    # base/quote above stay the real vault balances, the most the pool can pay out.
    virtual_base: float = 0.0
    virtual_quote: float = 0.0
    # Meteora DLMM: bins as [price quote-per-base, base, quote], lowest price first, and
    # which one is active. Empty when not read.
    bins: tuple = ()
    active_index: int = 0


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
        """One JSON-RPC call; the public endpoint throttles bursts (429), so back off and retry."""
        for attempt in range(4):
            async with self._sem:
                self.calls += 1
                r = await self._http.post(self._url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if r.status_code == 429 and attempt < 3:
                await asyncio.sleep(float(r.headers.get("retry-after") or 0) or 0.4 * 2 ** attempt)
                continue
            r.raise_for_status()
            return r.json().get("result")
        return None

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

    async def balance(self, address: str) -> int | None:
        """Lamports held by `address` (uncached), None if the RPC failed."""
        try:
            res = await self._call("getBalance", [address, {"commitment": "confirmed"}])
            return int(res["value"]) if res else None
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None

    async def token_balance(self, owner: str, mint: str) -> tuple[int, int] | None:
        """(raw amount, decimals) of `mint` held by `owner` across its token accounts (SPL and
        Token-2022), uncached; (0, 0) if none, None if the RPC failed."""
        try:
            res = await self._call(
                "getTokenAccountsByOwner",
                [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
            )
            raw, decimals = 0, 0
            for acc in (res or {}).get("value") or []:
                amt = acc["account"]["data"]["parsed"]["info"]["tokenAmount"]
                raw += int(amt["amount"])
                decimals = int(amt["decimals"])
            return raw, decimals
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None

    async def signature_status(self, signature: str) -> dict | None:
        """{"confirmationStatus", "err"} for a transaction signature; None if unknown yet or the RPC failed."""
        try:
            res = await self._call("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])
            return ((res or {}).get("value") or [None])[0]
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None

    async def is_program(self, address: str) -> bool | None:
        """True for executable accounts (programs like the System or Token program), None if the RPC failed."""
        try:
            async def fetch():
                value = (await self._call("getAccountInfo", [address, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}).get("value")
                return {"executable": bool((value or {}).get("executable"))}
            hit = await self._cached(f"rpc:exec:{address}", TTL_MINT, fetch)
            return bool(hit["executable"])
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None

    async def _multiple(self, addresses: list[str], encoding: str) -> list[dict | None]:
        out: list[dict | None] = []
        for i in range(0, len(addresses), 100):  # RPC limit per call
            res = await self._call("getMultipleAccounts", [addresses[i:i + 100], {"encoding": encoding}])
            out.extend((res or {}).get("value") or [None] * len(addresses[i:i + 100]))
        return out

    async def pool_reserves(self, pools: list[str]) -> dict[str, Reserves]:
        """Live reserves of the pools among `pools` whose program we read (two batched calls).

        Pools of other programs, and any read that fails, are simply left out: the
        caller keeps CoinGecko's snapshot for them.
        """
        if not pools:
            return {}
        try:
            async def fetch():
                accounts = await self._multiple(pools, "base64")
                layouts: dict[str, PoolLayout] = {}
                for addr, acc in zip(pools, accounts):
                    if acc and isinstance(acc.get("data"), list):
                        lay = parse_pool_account(acc.get("owner", ""), base64.b64decode(acc["data"][0]))
                        if lay:
                            layouts[addr] = lay
                if not layouts:
                    return {}
                vaults = [v for lay in layouts.values() for v in (lay.base_vault, lay.quote_vault)]
                configs = sorted({lay.fee_config for lay in layouts.values() if lay.fee_config})
                bin_arrays = {a: dlmm_bin_arrays(a, lay.active_id, lay.bin_step)
                              for a, lay in layouts.items() if lay.active_id is not None and lay.bin_step}
                arrays = [x for xs in bin_arrays.values() for x in xs]
                # Fee configs and bin arrays ride along: jsonParsed falls back to base64 for program accounts.
                parsed = await self._multiple(vaults + configs + arrays, "jsonParsed")
                array_data: dict[str, bytes] = {}
                for x, acc in zip(arrays, parsed[len(vaults) + len(configs):]):
                    if acc and isinstance(acc.get("data"), list):
                        array_data[x] = base64.b64decode(acc["data"][0])
                config_data: dict[str, bytes] = {}
                for c, acc in zip(configs, parsed[len(vaults):]):
                    if acc and isinstance(acc.get("data"), list):
                        config_data[c] = base64.b64decode(acc["data"][0])
                amounts: dict[str, tuple[int, int]] = {}
                for v, acc in zip(vaults, parsed[:len(vaults)]):
                    info = (((acc or {}).get("data") or {}).get("parsed") or {}).get("info") if acc else None
                    ta = (info or {}).get("tokenAmount") or {}
                    if "amount" in ta:
                        amounts[v] = (int(ta["amount"]), int(ta["decimals"]))
                out = {}
                for addr, lay in layouts.items():
                    if lay.base_vault not in amounts or lay.quote_vault not in amounts:
                        continue
                    (b_raw, b_dec), (q_raw, q_dec) = amounts[lay.base_vault], amounts[lay.quote_vault]
                    base = max(b_raw - lay.base_pending, 0) / 10 ** b_dec
                    quote = max(q_raw - lay.quote_pending, 0) / 10 ** q_dec
                    fee = lay.fee
                    if lay.fee_config:
                        fee = config_fee(lay.program, config_data.get(lay.fee_config, b""), lay.creator_fee_enabled)
                    v_base = v_quote = 0.0
                    if lay.liquidity and lay.sqrt_price:
                        v_base = lay.liquidity / lay.sqrt_price / 10 ** b_dec
                        v_quote = lay.liquidity * lay.sqrt_price / 10 ** q_dec
                    bins, active_index = [], 0
                    if addr in bin_arrays:
                        bins, active_index = parse_dlmm_bins(
                            [array_data[x] for x in bin_arrays[addr] if x in array_data],
                            lay.active_id, lay.bin_step, b_dec, q_dec)
                    if base > 0 and quote > 0:
                        out[addr] = [lay.base_mint, lay.quote_mint, base, quote, fee, lay.program,
                                     lay.pump_canonical, v_base, v_quote, bins, active_index]
                return out
            raw = await self._cached("rpc:reserves:v5:" + ",".join(sorted(pools)), TTL_RESERVES, fetch)
            return {a: Reserves(*v) for a, v in (raw or {}).items()}
        except (httpx.HTTPError, KeyError, TypeError, ValueError, struct.error):
            return {}
