from app.services.search import rank_tokens


def _pool(base: str, quote: str, reserve: float, vol: float) -> dict:
    return {
        "attributes": {"reserve_in_usd": str(reserve), "volume_usd": {"h24": str(vol)}},
        "relationships": {"base_token": {"data": {"id": base}}, "quote_token": {"data": {"id": quote}}},
    }


def _tok(tid: str, addr: str, sym: str, name: str) -> dict:
    return {"id": tid, "attributes": {"address": addr, "symbol": sym, "name": name}}


BODY = {
    "data": [
        _pool("bonk", "sol", 180_000, 159_000),
        _pool("bonk", "usdc", 188_000, 125_000),
        _pool("fake", "usdc", 1_690_000, 1),
        _pool("letsbonk", "sol", 78_000, 1_400),
    ],
    "included": [
        _tok("bonk", "Bonk111", "Bonk", "Bonk"),
        _tok("fake", "Fake111", "Bonk", "Bonk"),
        _tok("letsbonk", "Lets111", "LetsBONK", "LetsBONK"),
        _tok("sol", "So111", "SOL", "Wrapped SOL"),
        _tok("usdc", "USDC111", "USDC", "USD Coin"),
    ],
}


def test_ranks_by_volume_and_sums_pools():
    hits = rank_tokens("bonk", BODY)
    assert [h.mint for h in hits] == ["Bonk111", "Lets111", "Fake111"]
    assert hits[0].pools == 2 and hits[0].volume_24h_usd == 284_000
    assert hits[0].liquidity_usd == 184_000  # half of each pool's reserve


def test_pair_tokens_only_when_they_match():
    assert all(h.symbol not in ("SOL", "USDC") for h in rank_tokens("bonk", BODY))
    assert [h.symbol for h in rank_tokens("usd", BODY)] == ["USDC"]


def test_empty_body():
    assert rank_tokens("x", {}) == []


def test_fake_liquidity_is_flagged():
    body = {
        "data": [_pool("wsol", "usdc", 33_000_000, 48_000_000), _pool("copy", "usdc", 2_200_000_000, 109_000)],
        "included": [_tok("wsol", "So11", "SOL", "Wrapped SOL"), _tok("copy", "Ayi1", "SOL", "Solana"),
                     _tok("usdc", "USDC111", "USDC", "USD Coin")],
    }
    hits = {h.mint: h for h in rank_tokens("sol", body)}
    assert hits["Ayi1"].liquidity_suspect and not hits["So11"].liquidity_suspect
    assert not any(h.liquidity_suspect for h in rank_tokens("bonk", BODY))  # under $1M: not judged
