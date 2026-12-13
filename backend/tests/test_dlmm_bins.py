"""Meteora DLMM read bin by bin: PDA derivation, bin parsing, and selling into the book."""

import struct

from app.clients.solana_rpc import (
    METEORA_DLMM, b58decode, b58encode, dlmm_bin_arrays, find_program_address, parse_dlmm_bins,
)
from app.core.exit_model import Pool, book_pool, buy_side, optimal_split, pool_output_usd, reprice, scaled

PAIR = "6XAex22fAkvjenHg89jHzrcMKZdCU1nZJjdr25jsUaaa"  # gitleaks:allow (public FIGHT/USDC DLMM pool)


def test_b58_round_trip():
    for s in (PAIR, METEORA_DLMM, "11111111111111111111111111111111"):
        assert b58encode(b58decode(s)) == s


def test_bin_array_pda_matches_the_live_account():
    # Checked on mainnet 13 Dec 2026: owned by the DLMM program, index -75, lb_pair = PAIR.
    pda = find_program_address([b"bin_array", b58decode(PAIR), struct.pack("<q", -75)], METEORA_DLMM)
    assert pda == "2j6VmmKGwiXKSfYUTYAAffAuht47tAJg9fFFcFzdECaD"  # gitleaks:allow (public address)
    arrays = dlmm_bin_arrays(PAIR, -5186, 20)  # active bin -5186 sits in array -75
    assert pda in arrays and len(arrays) % 2 == 1


def bin_array(index: int, filled: dict[int, tuple[int, int]]) -> bytes:
    d = bytearray(56 + 70 * 144)
    struct.pack_into("<q", d, 8, index)
    for i, (x, y) in filled.items():
        struct.pack_into("<QQ", d, 56 + i * 144, x, y)
    return bytes(d)


def test_parse_bins_orders_by_price_and_finds_the_active_bin():
    # Array -1 holds bins -70..-1: base below the active bin -2 is gone, quote remains.
    arr = bin_array(-1, {66: (0, 5_000_000), 67: (0, 3_000_000), 68: (2_000_000_000, 1_000_000), 69: (4_000_000_000, 0)})
    bins, active = parse_dlmm_bins([arr], active_id=-2, bin_step=100, base_decimals=9, quote_decimals=6)
    assert [round(b[0] / bins[active][0], 4) for b in bins] == [round(1.01 ** k, 4) for k in (-2, -1, 0, 1)]
    assert bins[active][1:] == [2.0, 1.0, -2] and active == 2
    assert abs(bins[active][0] - 1.01 ** -2 * 1000) < 1e-9  # raw price x 10^(9-6)


def test_selling_into_a_book_walks_the_levels():
    # 3 levels: $1.00 holding 10 USDC, $0.99 holding 20, $0.98 holding 30; 1% fee.
    p = book_pool("p", "meteora", [(1.0, 10), (0.99, 20), (0.98, 30)], [(1.01, 50)], 1.0, 1.0, 0.01, 120)
    assert abs(pool_output_usd(p, 5) - 5 * 0.99) < 1e-12  # inside the first level
    tokens = 10 + 20 / 0.99 + 5 / 0.98  # after fee: empties two levels, 5 USDC from the third
    assert abs(pool_output_usd(p, tokens / 0.99) - 35) < 1e-9
    assert pool_output_usd(p, 1e9) == 60  # never more than the book holds
    # Split against a deep constant-product pool: the book takes flow only while its level beats it.
    cp = Pool("cp", "raydium", 1_000_000, 970_000, 1.0, 0.0)
    s = optimal_split([p, cp], 50)
    assert s.amounts[0] > 0 and abs(sum(s.amounts) - 50) < 1e-9
    assert s.output_usd >= pool_output_usd(cp, 50) and s.output_usd >= pool_output_usd(p, 50)


def test_book_reprices_scales_and_buys():
    p = book_pool("p", "meteora", [(1.0, 10), (0.99, 20)], [(1.01, 50), (1.02, 40)], 1.0, 2.0, 0.0, 200)
    r = reprice(p, 1.1)
    assert abs(r.bids[0][0] - 1.1) < 1e-12 and abs(r.asks[0][0] - 1.111) < 1e-12 and r.quote_reserve == 30
    assert scaled(p, 0.5).bids == ((1.0, 5.0), (0.99, 10.0))
    b = buy_side(p, token_price_usd=2.0)  # quote is worth $2: the first ask costs $2.02 a token
    assert abs(pool_output_usd(b, 2.02 * 10) - 10 * 2.0) < 1e-9  # $20.20 buys 10 tokens worth $20
    no_asks = book_pool("q", "meteora", [(1.0, 10)], [], 1.0, 1.0, 0.0, 10)
    assert buy_side(no_asks, 1.0).token_reserve == 0


def test_split_fills_a_sell_that_ends_inside_one_book_level():
    # One deep level: any sell smaller than it fills there entirely (USELESS $20, 13 Dec 2026).
    p = book_pool("p", "meteora", [(1.0, 1_000_000)], [], 1.0, 1.0, 0.0, 2_000_000)
    s = optimal_split([p], 20)
    assert abs(s.amounts[0] - 20) < 1e-9 and abs(s.output_usd - 20) < 1e-9
    # Next to a constant-product pool priced just below the level, the book takes the sell.
    cp = Pool("cp", "raydium", 1_000_000, 990_000, 1.0, 0.0)
    s = optimal_split([p, cp], 20)
    assert s.amounts[0] > 19.99 and abs(s.output_usd - 20) < 1e-6
