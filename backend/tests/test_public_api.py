"""Public API: rate limit, CORS and validation (no upstream calls)."""

from fastapi.testclient import TestClient

from app import main

MINT = "6d9fD5SxvN4DAG4SHQD8pebm8TM6XeSbYezPDjdapump"


def test_sliding_window_rate_limit():
    main._public_hits.clear()
    for i in range(main.PUBLIC_LIMIT):
        assert main.public_rate_ok("1.2.3.4", now=100.0 + i * 0.1)[0]
    ok, retry = main.public_rate_ok("1.2.3.4", now=105.0)
    assert not ok and 1 <= retry <= 61
    assert main.public_rate_ok("5.6.7.8", now=105.0)[0]  # other clients unaffected
    assert main.public_rate_ok("1.2.3.4", now=100.0 + main.PUBLIC_WINDOW_S + 0.05)[0]  # oldest hit expired


def test_cors_preflight_and_budget_validation():
    main._public_hits.clear()
    c = TestClient(main.app)
    r = c.options(f"/api/v1/maxsafe/{MINT}")
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    r = c.get(f"/api/v1/maxsafe/{MINT}?budget=2")
    assert r.status_code == 422 and r.headers["access-control-allow-origin"] == "*"
    r = c.get("/api/v1/maxsafe/not-an-address")
    assert r.status_code == 422


def test_rate_limited_request_gets_429_with_retry_after(monkeypatch):
    main._public_hits.clear()
    monkeypatch.setattr(main, "PUBLIC_LIMIT", 1)
    c = TestClient(main.app)
    h = {"cf-connecting-ip": "9.9.9.9"}
    c.get(f"/api/v1/maxsafe/{MINT}?budget=2", headers=h)  # 422, but counts
    r = c.get(f"/api/v1/maxsafe/{MINT}?budget=2", headers=h)
    assert r.status_code == 429 and "retry-after" in r.headers
