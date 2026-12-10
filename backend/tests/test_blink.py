"""Solana Actions endpoints: payload shape, CORS and error handling, with a stubbed trade check."""

from fastapi.testclient import TestClient

from app.schemas import Flag, JupiterRoundTrip, ReportMeta, TokenSummary, TradeCheck, TradeCheckReport

MINT = "NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump"  # gitleaks:allow (public Solana mint address)


def report(check: bool = True) -> TradeCheckReport:
    return TradeCheckReport(
        token=TokenSummary(mint=MINT, symbol="PUNCH", name="Punch", decimals=6, price_usd=0.0123,
                           exit_liquidity_usd=250_000, volume_24h_usd=1e6, solscan_url="", geckoterminal_url=""),
        check=TradeCheck(usd=500, tokens=39_000, value_usd=480, entry_loss_pct=1.7, sell_back_usd=483,
                         sell_back_low_usd=470, sell_back_high_usd=489, exit_loss_pct=1.7, round_trip_pct=3.4,
                         confidence="high", confidence_reasons=[], max_buy=[], max_position=[], curve=[])
        if check else None,
        jupiter=JupiterRoundTrip(buy_tokens=39_100, sell_usd=482.8, round_trip_pct=3.44,
                                 model_round_trip_pct=3.4, diff_pct=0.04, flagged=False) if check else None,
        pools=[],
        flags=[Flag(code="mint_authority", severity="high", title="Mint authority is active", detail="")],
        checks={},
        meta=ReportMeta(generated_at="", duration_ms=1, coingecko_calls=0, coingecko_cache_hits=0, jupiter_calls=0),
    )


def client(monkeypatch, tmp_path, rep=None):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PUBLIC_DOMAIN", "trueexit.example.com")
    from app import main

    async def fake_run(label, fn, *args):
        return rep or report()

    monkeypatch.setattr(main, "_run", fake_run)
    return TestClient(main.app)


def test_actions_json_maps_token_pages(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.get("/api/actions.json")
    assert r.headers["access-control-allow-origin"] == "*"
    assert {"pathPattern": "/token/*", "apiPath": "/api/actions/token/*"} in r.json()["rules"]


def test_get_returns_action_with_presets_and_input(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.get(f"/api/actions/token/{MINT}")
    a = r.json()
    assert r.status_code == 200 and r.headers["x-blockchain-ids"].startswith("solana:")
    assert a["icon"] == "https://trueexit.example.com/blink-icon.png"
    assert a["title"] == "Check before you buy PUNCH"
    hrefs = [x["href"] for x in a["links"]["actions"]]
    assert f"/api/actions/token/{MINT}?usd=500" in hrefs and hrefs[-1].endswith("?usd={usd}")
    assert all(x["type"] == "post" for x in a["links"]["actions"])


def test_post_returns_inline_result_without_transaction(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.post(f"/api/actions/token/{MINT}?usd=500", json={"account": "11111111111111111111111111111111"})
    body = r.json()
    assert body["type"] == "post" and "transaction" not in body
    nxt = body["links"]["next"]["action"]
    assert "$483" in nxt["title"]
    assert "−3.4%" in nxt["description"] and "Mint authority" in nxt["description"]
    assert "Not financial advice" in nxt["description"]
    assert nxt["links"]["actions"][0]["type"] == "external-link"


def test_post_without_pools_still_answers(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path, report(check=False)) as c:
        r = c.post(f"/api/actions/token/{MINT}?usd=100", json={"account": "x"})
    assert "no pool" in r.json()["links"]["next"]["action"]["title"]


def test_bad_amount_is_an_action_error(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.post(f"/api/actions/token/{MINT}?usd=lots", json={"account": "x"})
    assert r.status_code == 422 and "number" in r.json()["message"]
    assert r.headers["access-control-allow-origin"] == "*"


def test_options_preflight(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.options(f"/api/actions/token/{MINT}")
    assert r.status_code == 200 and "X-Action-Version" in r.headers["access-control-expose-headers"]


def test_external_link(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.post(f"/api/actions/open/{MINT}?usd=500", json={"account": "x"})
        g = c.get(f"/api/actions/open/{MINT}?usd=500", follow_redirects=False)
    assert r.json() == {"type": "external-link", "externalLink": f"https://trueexit.example.com/token/{MINT}?usd=500"}
    assert g.status_code == 302
