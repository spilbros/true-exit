"""Started without COINGECKO_API_KEY: a clear 503, not a stack trace."""

from fastapi.testclient import TestClient

from app import main


def _no_key(monkeypatch):
    def missing() -> str:
        raise RuntimeError("COINGECKO_API_KEY is not set")

    monkeypatch.setattr(main, "coingecko_api_key", missing)


def test_data_routes_say_the_key_is_missing(monkeypatch):
    _no_key(monkeypatch)
    c = TestClient(main.app)
    r = c.get("/api/token/So11111111111111111111111111111111111111112/check?usd=500")
    assert r.status_code == 503
    assert "COINGECKO_API_KEY" in r.json()["detail"]


def test_local_routes_still_answer(monkeypatch):
    _no_key(monkeypatch)
    c = TestClient(main.app)
    r = c.get("/api/health")
    assert r.status_code == 200
    assert r.json()["coingecko_key_configured"] is False
    assert c.get("/api/accuracy").status_code == 200
