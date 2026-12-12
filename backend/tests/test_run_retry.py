import asyncio

import httpx
import pytest
from fastapi import HTTPException

from app import main


def _status_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://example.test")
    return httpx.HTTPStatusError("boom", request=req, response=httpx.Response(code, request=req))


@pytest.fixture
def no_clients(monkeypatch):
    class Dummy:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    for name in ("CoinGeckoClient", "JupiterClient", "SolanaRPC"):
        monkeypatch.setattr(main, name, Dummy)
    monkeypatch.setitem(main.state, "cache", None)


def test_transient_upstream_error_is_retried_once(no_clients):
    calls = []

    async def flaky(cg, jup, rpc=None):
        calls.append(1)
        if len(calls) == 1:
            raise _status_error(503)
        return "ok"

    assert asyncio.run(main._run("t", flaky)) == "ok" and len(calls) == 2


def test_persistent_or_client_errors_are_not_retried_forever(no_clients):
    calls = []

    async def down(cg, jup, rpc=None):
        calls.append(1)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(HTTPException) as e:
        asyncio.run(main._run("t", down))
    assert e.value.status_code == 502 and len(calls) == 2

    calls.clear()

    async def missing(cg, jup, rpc=None):
        calls.append(1)
        raise _status_error(404)

    with pytest.raises(HTTPException) as e:
        asyncio.run(main._run("t", missing))
    assert e.value.status_code == 404 and len(calls) == 1
