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
import copy
import hashlib
import math
import struct
import time
from dataclasses import dataclass

import httpx

from app.clients.cache import TTLCache
from app.clients.sources import ADDRESS, SourceLog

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


def _accounts(params: list) -> list[str]:
    """The public accounts a JSON-RPC call reads (first param: one address or a list)."""
    first = params[0] if params else None
    items = first if isinstance(first, list) else [first]
    return [x for x in items if isinstance(x, str) and ADDRESS.match(x)]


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
    """Non-empty bins, lowest price first, as [price quote-per-base, base, quote, bin id] in
    token units, and the index of the active bin in that list (kept even when empty)."""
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
    bins = [[step ** i * scale, found[i][0] / 10 ** base_decimals, found[i][1] / 10 ** quote_decimals, i] for i in ids]
    return bins, ids.index(active_id)


TICKS_PER_ARRAY = {ORCA_WHIRLPOOL: 88, RAYDIUM_CLMM: 60}
CLMM_MAX_ARRAYS_EACH_SIDE = 10
TICKS_60_PCT = 9163  # ln(1 / 0.4) / ln(1.0001): a 60% price fall, or 2.5x up


def clmm_tick_arrays(program: str, pool: str, tick_current: int, spacing: int) -> tuple[list[str], tuple[int, int]]:
    """Tick-array accounts around the current tick and the tick range they cover.

    Whirlpool seeds the start index as a decimal string, Raydium CLMM as big-endian i32."""
    span = TICKS_PER_ARRAY[program] * spacing
    k = max(1, min(CLMM_MAX_ARRAYS_EACH_SIDE, math.ceil(TICKS_60_PCT / span)))
    center = tick_current // span * span
    pool_key = b58decode(pool)
    starts = [center + i * span for i in range(-k, k + 1)]
    seed = (lambda st: str(st).encode()) if program == ORCA_WHIRLPOOL else (lambda st: struct.pack(">i", st))
    return ([find_program_address([b"tick_array", pool_key, seed(st)], program) for st in starts],
            (starts[0], starts[-1] + span))


def parse_tick_arrays(program: str, arrays: list[bytes], spacing: int) -> list[list[int]]:
    """Initialized ticks with their liquidity_net, from Whirlpool (fixed or dynamic) or
    Raydium CLMM tick arrays."""
    out: list[list[int]] = []
    i128 = lambda d, o: int.from_bytes(d[o:o + 16], "little", signed=True)
    for d in arrays:
        if program == RAYDIUM_CLMM and len(d) >= 44 + 60 * 168:
            for i in range(60):
                o = 44 + i * 168
                tick, = struct.unpack_from("<i", d, o)
                net = i128(d, o + 4)
                if net:
                    out.append([tick, net])
        elif program == ORCA_WHIRLPOOL and len(d) == 9988:  # fixed: 88 ticks of 113 bytes
            start, = struct.unpack_from("<i", d, 8)
            for i in range(88):
                o = 12 + i * 113
                if d[o] and (net := i128(d, o + 1)):
                    out.append([start + i * spacing, net])
        elif program == ORCA_WHIRLPOOL and len(d) >= 60:  # dynamic: 1 byte when empty, 113 when set
            start, = struct.unpack_from("<i", d, 8)
            o = 60
            for i in range(88):
                if o >= len(d):
                    break
                if d[o]:
                    if net := i128(d, o + 1):
                        out.append([start + i * spacing, net])
                    o += 113
                else:
                    o += 1
    return sorted(out)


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
    tick_spacing: int = 0  # Whirlpool / Raydium CLMM: tick spacing and the current tick
    tick_current: int = 0
    adaptive: bool = False  # Whirlpool with an adaptive fee (Oracle account)
    raw: bytes = b""  # DLMM: the LbPair head, for the per-bin fee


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


def dlmm_fee_curve(data: bytes, now: float) -> list:
    """Meteora DLMM's per-bin fee, as a FeeCurve list (see core/pools.level_fee).

    The variable fee grows with the volatility accumulator, which a swap raises by
    10,000 for every bin it moves from the reference bin: va = min(v_ref + |ref - bin|
    * 10,000, max). The reference is reset as the program does at the start of a swap:
    after filter_period seconds since the last update the reference bin becomes the
    active one, and v_ref decays (x reduction_factor / 10,000) or, after decay_period,
    drops to 0 (MeteoraAg/dlmm-sdk lb_pair update_references).
    """
    base_factor, filter_period, decay_period, reduction, vfc, max_va = struct.unpack_from("<HHHHII", data, 8)
    power = data[34]
    va, v_ref, i_ref = struct.unpack_from("<IIi", data, 40)
    last, = struct.unpack_from("<q", data, 56)
    active, = struct.unpack_from("<i", data, 76)
    bin_step, = struct.unpack_from("<H", data, 80)
    elapsed = now - last
    if elapsed >= filter_period:
        i_ref = active
        v_ref = va * reduction // 10_000 if elapsed < decay_period else 0
    base = base_factor * bin_step * 10 * 10**power / DLMM_FEE_PRECISION
    # fee = base + ceil((va * bin_step)^2 * vfc / 1e11) / 1e9
    return [base, vfc, bin_step, 100_000_000_000, DLMM_FEE_PRECISION, max_va, v_ref, i_ref, 1]


def whirlpool_fee_curve(oracle: bytes, static_fee: float, tick_current: int, now: float) -> list | None:
    """Orca Whirlpool adaptive fee from its Oracle account, as a FeeCurve list.

    Oracle: discriminator, whirlpool, trade_enable_timestamp, then constants (filter,
    decay, reduction u16, control u32, max_va u32, tick_group_size u16, major-swap
    ticks u16) at 48 and variables (last reference update u64, last major swap u64,
    v_ref u32, group reference i32, va u32) at 82. Per tick group crossed:
    fee = static + ceil(control * (va * group_size)^2 / 1e13) per 1e6, va as in DLMM
    with the group index for the bin (orca-so/whirlpools state/oracle.rs,
    manager/fee_rate_manager.rs).
    """
    if len(oracle) < 110:
        return None
    filter_period, decay_period, reduction, control, max_va, group = struct.unpack_from("<HHHIIH", oracle, 48)
    last_ref, last_major, v_ref, g_ref, va = struct.unpack_from("<QQIiI", oracle, 82)
    if not group:
        return None
    g_now = tick_current // group
    if now - last_ref > 3_600:
        g_ref, v_ref = g_now, 0
    else:
        elapsed = now - max(last_ref, last_major)
        if elapsed >= filter_period:
            g_ref = g_now
            v_ref = va * reduction // 10_000 if elapsed < decay_period else 0
    return [static_fee, control, group, 10_000_000_000_000, CLMM_FEE_DENOMINATOR, max_va, v_ref, g_ref, group]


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
                          liquidity=u128(49), sqrt_price=u128(65) / Q64,
                          tick_spacing=struct.unpack_from("<H", data, 41)[0],
                          tick_current=struct.unpack_from("<i", data, 81)[0],
                          # fee tier index differs from tick spacing: an adaptive-fee pool with an Oracle
                          adaptive=struct.unpack_from("<H", data, 43)[0] != struct.unpack_from("<H", data, 41)[0])
    if owner == RAYDIUM_CLMM and len(data) >= 269:
        return PoolLayout(owner, key(73), key(105), key(137), key(169), fee_config=key(9),
                          liquidity=u128(237), sqrt_price=u128(253) / Q64,
                          tick_spacing=struct.unpack_from("<H", data, 235)[0],
                          tick_current=struct.unpack_from("<i", data, 269)[0])
    if owner == METEORA_DLMM and len(data) >= 216:
        active_id, = struct.unpack_from("<i", data, 76)
        bin_step, = struct.unpack_from("<H", data, 80)
        return PoolLayout(owner, key(88), key(120), key(152), key(184), fee=dlmm_fee(data),
                          active_id=active_id, bin_step=bin_step, raw=data[:96])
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
    # Whirlpool / Raydium CLMM read tick by tick: raw L and sqrt price (sqrt of raw quote
    # per raw base), the current tick, initialized ticks as [tick, liquidity_net] and the
    # tick range the fetched arrays cover (outside it the depth is unknown).
    liquidity: float = 0.0
    sqrt_price: float = 0.0
    tick_current: int = 0
    ticks: tuple = ()
    tick_range: tuple = ()
    base_decimals: int = 0
    quote_decimals: int = 0
    # Fee that changes along the swap (DLMM bins, adaptive Whirlpools): see core/pools.level_fee.
    fee_curve: tuple = ()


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
        self.log = SourceLog()  # evidence trail; the RPC URL itself is never recorded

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
            self.log.rpc(method, _accounts(params), fetched_at=time.time(), cached=False)
            return r.json().get("result")
        return None

    def uncached(self) -> SolanaRPC:
        """The same client, reading everything fresh (the live accuracy check compares a
        pool's state with a Jupiter quote taken the same second)."""
        clone = copy.copy(self)
        clone._cache = None
        return clone

    async def _cached(self, key: str, ttl: float, fetch):
        if self._cache is not None:
            hit = self._cache.get_entry(key)
            if hit is not None:
                self.log.rpc_cached(key, fetched_at=hit[1] - ttl)
                return hit[0]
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
                tick_arrays = {a: clmm_tick_arrays(lay.program, a, lay.tick_current, lay.tick_spacing)
                               for a, lay in layouts.items() if lay.tick_spacing and lay.program in TICKS_PER_ARRAY}
                oracles = {a: find_program_address([b"oracle", b58decode(a)], ORCA_WHIRLPOOL)
                           for a, lay in layouts.items() if lay.adaptive}
                arrays = ([x for xs in bin_arrays.values() for x in xs] + [x for xs, _ in tick_arrays.values() for x in xs]
                          + list(oracles.values()))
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
                    clmm: list = [0.0, 0.0, 0, [], [], b_dec, q_dec]
                    if addr in tick_arrays:
                        xs, rng = tick_arrays[addr]
                        clmm = [float(lay.liquidity), lay.sqrt_price, lay.tick_current,
                                parse_tick_arrays(lay.program, [array_data[x] for x in xs if x in array_data], lay.tick_spacing),
                                list(rng), b_dec, q_dec]
                    now = time.time()
                    curve: list = []
                    if lay.raw:
                        curve = dlmm_fee_curve(lay.raw, now)
                    elif addr in oracles and oracles[addr] in array_data and fee is not None:
                        curve = whirlpool_fee_curve(array_data[oracles[addr]], fee, lay.tick_current, now) or []
                    if base > 0 and quote > 0:
                        out[addr] = [lay.base_mint, lay.quote_mint, base, quote, fee, lay.program,
                                     lay.pump_canonical, v_base, v_quote, bins, active_index, *clmm, curve]
                return out
            raw = await self._cached("rpc:reserves:v7:" + ",".join(sorted(pools)), TTL_RESERVES, fetch)
            return {a: Reserves(*v) for a, v in (raw or {}).items()}
        except (httpx.HTTPError, KeyError, TypeError, ValueError, struct.error):
            return {}
