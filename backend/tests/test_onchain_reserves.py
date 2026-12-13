"""On-chain constant-product reserves: account parsing and how they replace CoinGecko's snapshot."""

import struct

import pytest
from dataclasses import replace

from app.clients.solana_rpc import (
    METEORA_DLMM, ORCA_WHIRLPOOL, PUMPSWAP, RAYDIUM_AMM_V4, RAYDIUM_CLMM, Reserves, b58encode,
    parse_clmm_config, parse_pool_account,
)
from app.core.exit_model import Pool, optimal_split, pool_output_usd
from app.core.pools import BuiltPool, onchain_price_usd, reconcile_prices, with_onchain_reserves

SOL = "So11111111111111111111111111111111111111112"
MINT = "oraim8c9d1nkfuQk9EzGYEUGxqL3MHQYndRw1huVo5h"


def key(n: int) -> bytes:
    return bytes([n]) * 32


def test_b58encode_known_values():
    assert b58encode(bytes(32)) == "1" * 32
    assert b58encode(bytes.fromhex("069b8857feab8184fb687f634618c035dac439dc1aeb3b5598a0f00000000001")) == SOL


def test_parse_raydium_amm_v4():
    d = bytearray(752)
    struct.pack_into("<QQQQ", d, 176, 25, 10_000, 7, 9)  # fee num/den, pending base/quote
    d[336:368], d[368:400], d[400:432], d[432:464] = key(1), key(2), key(3), key(4)
    lay = parse_pool_account(RAYDIUM_AMM_V4, bytes(d))
    assert lay.fee == 0.0025 and (lay.base_pending, lay.quote_pending) == (7, 9)
    assert (lay.base_vault, lay.quote_vault, lay.base_mint, lay.quote_mint) == tuple(b58encode(key(i)) for i in (1, 2, 3, 4))


def test_parse_pumpswap():
    d = bytearray(301)
    d[43:75], d[75:107], d[139:171], d[171:203] = key(5), key(6), key(7), key(8)
    d[245:261] = (17_584_492_506).to_bytes(16, "little", signed=True)  # boosted pool, 10 Dec 2026
    lay = parse_pool_account(PUMPSWAP, bytes(d))
    assert lay.fee is None and lay.quote_pending == -17_584_492_506  # adds 17.58 SOL of virtual depth
    d[245:261] = (-82_963_734).to_bytes(16, "little", signed=True)
    assert parse_pool_account(PUMPSWAP, bytes(d)).quote_pending == 82_963_734
    assert (lay.base_mint, lay.quote_mint, lay.base_vault, lay.quote_vault) == tuple(b58encode(key(i)) for i in (5, 6, 7, 8))


def test_other_programs_are_ignored():
    assert parse_pool_account("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", bytes(800)) is None


def test_parse_orca_whirlpool():
    d = bytearray(653)
    struct.pack_into("<H", d, 45, 500)  # 0.05%, the BONK/SOL pool on 11 Dec 2026
    d[49:65] = (350_598_082_759_476).to_bytes(16, "little")
    d[65:81] = (int(55.43 * 2**64)).to_bytes(16, "little")
    d[101:133], d[133:165], d[181:213], d[213:245] = key(1), key(2), key(3), key(4)
    lay = parse_pool_account(ORCA_WHIRLPOOL, bytes(d))
    assert lay.fee == 0.0005 and lay.liquidity == 350_598_082_759_476
    assert abs(lay.sqrt_price - 55.43) < 1e-9
    assert (lay.base_mint, lay.base_vault, lay.quote_mint, lay.quote_vault) == tuple(b58encode(key(i)) for i in (1, 2, 3, 4))


def test_parse_raydium_clmm_and_its_config():
    d = bytearray(1544)
    d[9:41], d[73:105], d[105:137], d[137:169], d[169:201] = key(9), key(1), key(2), key(3), key(4)
    d[237:253] = (9_247_508_072_275).to_bytes(16, "little")
    d[253:269] = (2**64 * 3).to_bytes(16, "little")
    lay = parse_pool_account(RAYDIUM_CLMM, bytes(d))
    assert lay.fee is None and lay.fee_config == b58encode(key(9)) and lay.sqrt_price == 3.0
    assert (lay.base_mint, lay.quote_mint, lay.base_vault, lay.quote_vault) == tuple(b58encode(key(i)) for i in (1, 2, 3, 4))
    cfg = bytearray(117)
    struct.pack_into("<I", cfg, 47, 2500)
    assert parse_clmm_config(bytes(cfg)) == 0.0025


def test_parse_meteora_dlmm_fee():
    d = bytearray(904)
    struct.pack_into("<H", d, 8, 2500)  # base_factor
    struct.pack_into("<H", d, 80, 80)  # bin_step: 2500 * 80 * 10 / 1e9 = 0.2%
    d[88:120], d[120:152], d[152:184], d[184:216] = key(1), key(2), key(3), key(4)
    lay = parse_pool_account(METEORA_DLMM, bytes(d))
    assert abs(lay.fee - 0.002) < 1e-12 and lay.liquidity == 0
    struct.pack_into("<I", d, 16, 7_500)  # variable_fee_control
    struct.pack_into("<I", d, 40, 10_000)  # volatility_accumulator
    assert parse_pool_account(METEORA_DLMM, bytes(d)).fee > 0.002


def test_capped_pool_pays_no_more_than_it_holds():
    deep = Pool("p", "orca", 1_000_000, 1_000_000, 1.0, 0.0, True, quote_cap=1_000)
    assert pool_output_usd(deep, 10) == pytest.approx(10, rel=1e-4)  # small sell: virtual depth
    assert pool_output_usd(deep, 50_000) == 1_000  # large sell: capped
    other = Pool("q", "raydium", 10_000, 10_000, 1.0, 0.0)
    split = optimal_split([deep, other], 20_000)
    assert split.amounts[0] < 1_100 and split.output_usd > 1_000  # the rest goes to the other pool


def test_concentrated_pool_gets_active_depth_and_real_liquidity():
    snap = built("w", "orca", 1_000, 1_000, concentrated=True)  # $60/token, CoinGecko's 50/50 guess
    r = Reserves(MINT, SOL, 2_000.0, 50.0, 0.0005, ORCA_WHIRLPOOL, virtual_base=100_000.0, virtual_quote=100_000.0)
    (b,) = with_onchain_reserves([snap], {"w": r}, MINT)
    assert b.onchain and b.fee_source == "on-chain" and b.pool.fee == 0.0005
    assert b.pool.quote_cap == 50.0 and b.pool.liquidity_usd == pytest.approx((2_000 + 50) * 60)
    assert b.spot_price_usd == pytest.approx(60.0)
    (c,) = reconcile_prices([b], 66.0)  # re-centred like x*y=k: L kept, cap kept
    assert c.pool.token_reserve * c.pool.quote_reserve == pytest.approx(1e10) and c.pool.quote_cap == 50.0


def built(address, dex, tok, quote, concentrated=False):
    return BuiltPool(Pool(address, dex, tok, quote, 60.0, 0.003, concentrated), "dex default", SOL)


def test_onchain_reserves_replace_the_snapshot_and_set_the_price():
    # CoinGecko's snapshot prices the token 4% above the live pool (the MAX case).
    snap = built("ray", "raydium", 1_000_000, 1.04, False)
    clmm = built("orca", "orca", 500_000, 0.52, True)
    live = {"ray": Reserves(SOL, MINT, 10.0, 10_000_000, 0.0025, RAYDIUM_AMM_V4)}  # SOL is base here
    pools = with_onchain_reserves([snap, clmm], live, MINT)
    ray = pools[0]
    assert ray.onchain and ray.pool.token_reserve == 10_000_000 and ray.pool.quote_reserve == 10.0
    assert ray.pool.fee == 0.0025 and ray.fee_source == "on-chain"
    assert not pools[1].onchain
    price = onchain_price_usd(pools)
    assert abs(price - 60e-6) < 1e-12
    rec = reconcile_prices(pools, price)
    assert all(abs(b.spot_price_usd - price) / price < 1e-9 for b in rec)


def test_mismatched_pair_keeps_the_snapshot():
    snap = built("ray", "raydium", 1_000_000, 1.0)
    other = {"ray": Reserves("X" * 43, SOL, 5.0, 5.0, 0.0025, RAYDIUM_AMM_V4)}
    assert with_onchain_reserves([snap], other, MINT)[0].onchain is False
    assert onchain_price_usd([snap]) is None


def test_pumpswap_graduate_without_suffix_gets_tiered_fee():
    # JOLLY-like: mint without the "pump" suffix, pool account has a coin creator.
    snap = BuiltPool(Pool("pp", "pumpswap", 1.0, 1.0, 60.0, 0.003, False), "pumpswap flat", SOL)
    live = {"pp": Reserves(MINT, SOL, 300_000_000, 40.0, None, PUMPSWAP, True)}  # ~12k USD mcap
    b = with_onchain_reserves([snap], live, MINT)[0]
    assert b.pool.fee == 0.0125 and b.fee_source == "pumpswap tier"
    live = {"pp": Reserves(MINT, SOL, 300_000_000, 40.0, None, PUMPSWAP, False)}
    assert with_onchain_reserves([snap], live, MINT)[0].pool.fee == 0.003


def test_parse_raydium_cpmm_and_config():
    from app.clients.solana_rpc import RAYDIUM_CPMM, parse_cpmm_config
    d = bytearray(637)
    d[8:40], d[72:104], d[104:136], d[168:200], d[200:232] = key(9), key(1), key(2), key(3), key(4)
    struct.pack_into("<QQQQ", d, 341, 10, 20, 30, 40)  # protocol 0/1, fund 0/1
    d[390] = 1
    struct.pack_into("<QQ", d, 397, 5, 6)  # creator fees 0/1
    lay = parse_pool_account(RAYDIUM_CPMM, bytes(d))
    assert (lay.base_vault, lay.quote_vault, lay.base_mint, lay.quote_mint) == tuple(b58encode(key(i)) for i in (1, 2, 3, 4))
    assert (lay.base_pending, lay.quote_pending) == (10 + 30 + 5, 20 + 40 + 6)
    assert lay.fee_config == b58encode(key(9)) and lay.creator_fee_enabled
    cfg = bytearray(236)
    struct.pack_into("<Q", cfg, 12, 2500)  # 0.25%
    struct.pack_into("<Q", cfg, 108, 500)  # creator 0.05%
    assert parse_cpmm_config(bytes(cfg), False) == 0.0025
    assert parse_cpmm_config(bytes(cfg), True) == 0.003


def test_thin_pair_token_caps_or_drops_the_pool():
    from app.core.pools import cap_by_via_depth
    thin = "si16z" + "1" * 38
    def via_pool(via_liq):
        b = BuiltPool(Pool("p", "raydium", 1_000_000, 10.0, 100.0, 0.0025, False), "on-chain", thin)
        return replace(b, via_liquidity_usd=via_liq)  # quote side worth $1,000
    assert cap_by_via_depth([via_pool(1_050)]) == []  # only $50 outside: nowhere to sell
    capped = cap_by_via_depth([via_pool(1_400)])[0]  # $400 outside -> quote side capped at $200
    assert abs(capped.pool.quote_reserve * 100 - 200) < 1e-6
    assert abs(capped.spot_price_usd - via_pool(1_400).spot_price_usd) < 1e-12
    deep = via_pool(900_000)  # under LIQUID_VIA_USD, but plenty outside: untouched
    assert cap_by_via_depth([deep])[0].pool.quote_reserve == 10.0


def test_pool_pricing_its_pair_token_off_itself_is_dropped():
    from app.core.pools import build_pools

    def pool(addr, quote_mint, tok_bal, q_bal, q_price, tok_in_quote):
        return {"attributes": {"address": addr, "base_token_balance": tok_bal, "quote_token_balance": q_bal,
                               "quote_token_price_usd": q_price, "base_token_price_quote_token": tok_in_quote,
                               "name": "X / Y"},
                "relationships": {"dex": {"data": {"id": "raydium-clmm"}},
                                  "base_token": {"data": {"id": f"solana_{MINT}"}},
                                  "quote_token": {"data": {"id": f"solana_{quote_mint}"}}}}
    junk = "JunkMint1111111111111111111111111111111111"
    # 301 of the token against $13.9M of a pair token priced off this very pool (IOTA / SOL)
    built_pools = build_pools([pool("a", junk, 301, 968_800_000, 0.01434, 46_000),
                               pool("b", SOL, 1_000, 60_000, 1.0, 60.0)], MINT)
    assert [b.pool.address for b in built_pools] == ["b"]


def test_one_sided_concentrated_pool_barely_moves_the_reference_price():
    # 2027, 13 Dec 2026: pumpswap 143.8M tokens / 151.2 SOL; a Raydium CLMM out of range
    # holding 9.2M tokens and 0.05 SOL, its active-liquidity spot 79% above.
    pump = replace(built("pump", "pumpswap", 143_806_872, 151.214), onchain=True)
    clmm_pool = Pool("clmm", "raydium-clmm", 104_317_360, 196.47, 60.0, 0.0015, True,
                     quote_cap=0.051, tvl_usd=558.0)
    clmm = replace(BuiltPool(clmm_pool, "on-chain", SOL), onchain=True)
    price = onchain_price_usd([pump, clmm])
    assert abs(price / pump.spot_price_usd - 1) < 0.001


def test_a_near_empty_onchain_pool_does_not_set_the_price():
    # LOOK, 13 Dec 2026: an emptied DLMM pool 2.3x above the market, next to real pools
    # CoinGecko reads, must not become the reference.
    empty = replace(built("dlmm", "meteora", 1_000, 0.0001 * 2.3), onchain=True)
    real = built("damm", "meteora", 1_000_000, 50.0)
    assert onchain_price_usd([empty, real]) is None
