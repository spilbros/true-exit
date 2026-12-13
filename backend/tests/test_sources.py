"""Evidence trail: every report lists the upstream calls behind it, without credentials."""

import asyncio

import httpx

from app import main
from app.clients.cache import TTLCache
from app.clients.coingecko import BASE_URL, CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.clients.sources import SourceLog, template_path
from app.schemas import ReportMeta

MINT = "6d9fD5SxvN4DAG4SHQD8pebm8TM6XeSbYezPDjdapump"
POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
# Placeholders standing in for credentials: neither may reach a report.
CG_PLACEHOLDER = "do-not-leak-cg"
RPC_PLACEHOLDER = "https://rpc.example/?token=do-not-leak-rpc"


def _cg(handler, cache=None) -> CoinGeckoClient:
    cg = CoinGeckoClient(CG_PLACEHOLDER, cache=cache)
    cg._http = httpx.AsyncClient(base_url=BASE_URL, headers={"x-cg-pro-api-key": CG_PLACEHOLDER},
                                 transport=httpx.MockTransport(handler))
    return cg


def test_template_path_replaces_addresses():
    assert template_path(f"/onchain/networks/solana/tokens/{MINT}/pools") == (
        "/onchain/networks/solana/tokens/{address}/pools", [MINT])
    assert template_path(f"/onchain/networks/solana/pools/multi/{POOL},{MINT}") == (
        "/onchain/networks/solana/pools/multi/{addresses}", [POOL, MINT])


def test_coingecko_call_is_logged_with_a_public_check_link_and_cache_time():
    async def go():
        cache = TTLCache(":memory:")
        cg = _cg(lambda req: httpx.Response(200, json={"data": {"attributes": {"symbol": "PINO"}}}), cache)
        await cg.token(MINT)
        first = cg.log.items[0]
        cg2 = _cg(lambda req: httpx.Response(500), cache)  # must be served from the cache
        await cg2.token(MINT)
        return first, cg2.log.items[0]

    fresh, cached = asyncio.run(go())
    assert fresh["provider"] == "coingecko" and fresh["role"] == "market"
    assert fresh["endpoint"] == "GET /api/v3/onchain/networks/solana/tokens/{address}"
    assert fresh["url"] == f"{BASE_URL}/networks/solana/tokens/{MINT}"
    assert fresh["check_url"] == f"https://www.geckoterminal.com/solana/tokens/{MINT}"
    assert fresh["cached"] is False and fresh["addresses"] == [MINT]
    assert cached["cached"] is True
    assert cached["fetched_at"] == fresh["fetched_at"]  # when it was really fetched, not now


def test_duplicate_calls_are_logged_once():
    log = SourceLog()
    for _ in range(3):
        log.coingecko(BASE_URL, f"/networks/solana/tokens/{MINT}/info", None, fetched_at=0.0, cached=True)
    assert len(log.items) == 1 and log.items[0]["role"] == "risk"


def test_jupiter_quote_url_is_the_checkable_link():
    async def go():
        jup = JupiterClient()
        jup._http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"outAmount": "123"})))
        await jup.quote(MINT, "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", 1000)
        return jup.log.items

    [s] = asyncio.run(go())
    assert s["role"] == "quote" and s["url"] == s["check_url"]
    assert s["url"].startswith("https://lite-api.jup.ag/swap/v1/quote?inputMint=" + MINT)


def test_rpc_url_is_never_recorded():
    async def go():
        rpc = SolanaRPC(RPC_PLACEHOLDER)
        rpc._http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"result": {"value": None}})))
        await rpc._call("getAccountInfo", [MINT, {"encoding": "jsonParsed"}])
        return rpc

    rpc = asyncio.run(go())
    [s] = rpc.log.items
    assert s["url"] is None and s["check_url"] == f"https://solscan.io/account/{MINT}"
    assert s["endpoint"] == "getAccountInfo" and s["addresses"] == [MINT]


def test_report_meta_gets_sources_without_any_secret():
    class Report:
        meta = ReportMeta(generated_at="x", duration_ms=1, coingecko_calls=1, coingecko_cache_hits=0, jupiter_calls=1)

    cg, jup, rpc = SourceLog(), SourceLog(), SourceLog()
    jup.jupiter("https://lite-api.jup.ag/swap/v1/quote", {"inputMint": MINT, "outputMint": POOL, "amount": 1}, fetched_at=1.0)
    cg.coingecko(BASE_URL, f"/networks/solana/tokens/{MINT}/pools", {"page": 1}, fetched_at=1.0, cached=False)
    rpc.rpc("getMultipleAccounts", [POOL, MINT], fetched_at=1.0, cached=False)
    clients = [type("C", (), {"log": log})() for log in (jup, cg, rpc)]
    report = Report()
    main.attach_sources(report, *clients)
    providers = [s.provider for s in report.meta.sources]
    assert providers == ["coingecko", "solana_rpc", "jupiter"]
    dumped = report.meta.model_dump_json()
    assert "do-not-leak" not in dumped and "rpc.example" not in dumped


def test_attach_sources_ignores_results_without_meta():
    main.attach_sources("ok", object())  # no error, nothing to fill
