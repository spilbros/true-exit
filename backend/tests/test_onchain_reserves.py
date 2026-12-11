"""On-chain constant-product reserves: account parsing and how they replace CoinGecko's snapshot."""

import struct
from dataclasses import replace

from app.clients.solana_rpc import PUMPSWAP, RAYDIUM_AMM_V4, Reserves, b58encode, parse_pool_account
from app.core.exit_model import Pool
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
    assert parse_pool_account("whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc", bytes(800)) is None


def built(address, dex, tok, quote, concentrated=False):
    return BuiltPool(Pool(address, dex, tok, quote, 60.0, 0.003, concentrated), "dex default", SOL)


def test_onchain_reserves_replace_the_snapshot_and_set_the_price():
    # CoinGecko's snapshot prices the token 4% above the live pool (the MAX case).
    snap = built("ray", "raydium", 1_000_000, 1.04, False)
    clmm = built("orca", "orca", 500_000, 0.52, True)
    live = {"ray": Reserves(SOL, MINT, 1.0, 1_000_000, 0.0025, RAYDIUM_AMM_V4)}  # SOL is base here
    pools = with_onchain_reserves([snap, clmm], live, MINT)
    ray = pools[0]
    assert ray.onchain and ray.pool.token_reserve == 1_000_000 and ray.pool.quote_reserve == 1.0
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
