"""Live verification endpoint: shape and error handling, with a stubbed service."""

from fastapi.testclient import TestClient

from app.schemas import ReportMeta, Verification, VerifyRow

MINT = "NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump"  # gitleaks:allow (public Solana mint address)


def client(monkeypatch, tmp_path, result):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app import main

    async def fake_run(label, fn, *args):
        return result

    monkeypatch.setattr(main, "_run", fake_run)
    return TestClient(main.app)


def test_verify_returns_rows(monkeypatch, tmp_path):
    v = Verification(mint=MINT, symbol="PUNCH", price_usd=0.01, checked_at="2026-12-13T00:00:00+00:00", rows=[
        VerifyRow(size_usd=100, tokens=10_000, model_usd=98.9, low_usd=97.0, high_usd=99.5, confidence="high",
                  jupiter_usd=98.8, jupiter_route=["Pump.fun Amm"], error_pct=0.1, in_range=True)],
        meta=ReportMeta(generated_at="", duration_ms=1, coingecko_calls=0, coingecko_cache_hits=0, jupiter_calls=4))
    with client(monkeypatch, tmp_path, v) as c:
        r = c.get(f"/api/token/{MINT}/verify")
    assert r.status_code == 200 and r.json()["rows"][0]["in_range"] is True


def test_verify_without_pools_is_404(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path, None) as c:
        assert c.get(f"/api/token/{MINT}/verify").status_code == 404
