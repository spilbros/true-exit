"""Solana Actions endpoints: payload shape, CORS and error handling, with a stubbed trade check."""

from fastapi.testclient import TestClient

from app.actions import blink
from app.schemas import Flag, JupiterRoundTrip, MaxSell, ReportMeta, TokenSummary, TradeCheck, TradeCheckReport

MINT = "NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump"  # gitleaks:allow (public Solana mint address)


def report(check: bool = True) -> TradeCheckReport:
    return TradeCheckReport(
        token=TokenSummary(mint=MINT, symbol="PUNCH", name="Punch", decimals=6, price_usd=0.0123,
                           exit_liquidity_usd=250_000, volume_24h_usd=1e6, solscan_url="", geckoterminal_url=""),
        check=TradeCheck(usd=500, tokens=39_000, value_usd=480, entry_loss_pct=1.7, sell_back_usd=483,
                         sell_back_low_usd=470, sell_back_high_usd=489, exit_loss_pct=1.7, round_trip_pct=3.4,
                         confidence="high", confidence_reasons=[], max_buy=[], max_position=[], curve=[],
                         max_safe=[MaxSell(max_loss_pct=3, sell_usd=354.2, share_of_position=None)])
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
    checks = [x for x in a["links"]["actions"] if x["type"] == "post"]
    hrefs = [x["href"] for x in checks]
    assert f"/api/actions/token/{MINT}?usd=500" in hrefs and hrefs[-1].endswith("?usd={usd}")
    assert [x["type"] for x in a["links"]["actions"]] == ["post"] * 4 + ["transaction"]


def test_post_returns_inline_result_with_a_priced_buy_button(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.post(f"/api/actions/token/{MINT}?usd=500", json={"account": "11111111111111111111111111111111"})
    body = r.json()
    assert body["type"] == "post" and "transaction" not in body
    nxt = body["links"]["next"]["action"]
    assert "$483" in nxt["title"]
    assert "−3.4%" in nxt["description"] and "Mint authority" in nxt["description"]
    assert "Not financial advice" in nxt["description"]
    buy, full = nxt["links"]["actions"][:2]
    assert buy == {"type": "transaction", "label": "Buy $500 · −3.4% round trip",
                   "href": f"/api/actions/buy/{MINT}?usd=500"}
    assert full["type"] == "external-link" and "error" not in nxt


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


def flagged(code: str) -> TradeCheckReport:
    r = report()
    r.flags.append(Flag(code=code, severity="high", title=code, detail=""))
    return r


def test_freeze_authority_or_honeypot_withholds_the_buy():
    for code, words in (("freeze_authority", "freeze authority"), ("honeypot", "honeypot")):
        r = flagged(code)
        assert words in blink.buy_block_reason(r)
        a = blink.result_action("https://x", r, 500)
        assert all(x["type"] != "transaction" for x in a["links"]["actions"])
        assert words in a["error"]["message"]
        assert all(x["type"] != "transaction" for x in blink.intro_action("https://x", r)["links"]["actions"])


def test_no_way_back_out_withholds_the_buy():
    r = report()
    r.jupiter = None
    assert "no route to sell" in blink.buy_block_reason(r)
    assert "no pool" in blink.buy_block_reason(report(check=False))


def test_intro_offers_the_max_safe_buy(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        a = c.get(f"/api/actions/token/{MINT}").json()
    assert a["links"]["actions"][-1] == {"type": "transaction", "label": "Buy max safe $354 (≤3% round trip)",
                                         "href": f"/api/actions/buy/{MINT}?usd=354"}


def test_buy_needs_an_account(monkeypatch, tmp_path):
    with client(monkeypatch, tmp_path) as c:
        r = c.post(f"/api/actions/buy/{MINT}?usd=50", json={})
        small = c.post(f"/api/actions/buy/{MINT}?usd=1", json={"account": MINT})
    assert r.status_code == 400 and "wallet" in r.json()["message"]
    assert small.status_code == 422


def test_buy_returns_the_transaction_and_chains_to_bought(monkeypatch, tmp_path):
    tx = blink.transaction_response("AQAB", "Swap", f"/api/actions/bought/{MINT}?sym=PUNCH")
    from app import main

    async def confirmed(rpc, sig):
        return "confirmed"

    monkeypatch.setattr(main, "confirm", confirmed)
    with client(monkeypatch, tmp_path, tx) as c:
        r = c.post(f"/api/actions/buy/{MINT}?usd=50", json={"account": MINT})
        sig = "5" * 87
        done = c.post(f"/api/actions/bought/{MINT}?sym=PUNCH", json={"account": MINT, "signature": sig})
        bad = c.post(f"/api/actions/bought/{MINT}", json={"account": MINT, "signature": "nope"})
    assert r.json()["type"] == "transaction" and r.json()["links"]["next"]["type"] == "post"
    assert r.headers["access-control-allow-origin"] == "*"
    d = done.json()
    assert d["type"] == "completed" and d["title"] == "Bought PUNCH" and f"solscan.io/tx/{sig}" in d["description"]
    assert bad.status_code == 422


def test_completed_action_says_what_happened():
    assert blink.completed_action("https://x", MINT, "P", "s", "failed")["title"] == "The P swap failed"
    assert "not confirmed yet" in blink.completed_action("https://x", MINT, "P", "s", "pending")["description"]


def test_confirm_polls_until_confirmed_failed_or_timeout():
    import asyncio

    from app.services.buy import confirm

    class RPC:
        def __init__(self, seq):
            self.seq = list(seq)

        async def signature_status(self, sig):
            return self.seq.pop(0) if self.seq else None

    run = lambda seq, t=1.0: asyncio.run(confirm(RPC(seq), "s", timeout=t, poll=0.01))
    assert run([None, {"confirmationStatus": "processed", "err": None}, {"confirmationStatus": "confirmed", "err": None}]) == "confirmed"
    assert run([{"confirmationStatus": "confirmed", "err": {"InstructionError": [2, {"Custom": 6001}]}}]) == "failed"
    assert run([], t=0.05) == "pending"


def test_sell_amount_caps_the_safe_size_at_the_balance():
    from app.services.sell import sell_amount

    assert sell_amount("safe", 5_000_000, 6, 2.5) == 2_500_000
    assert sell_amount("safe", 1_000_000, 6, 2.5) == 1_000_000
    assert sell_amount("25", 1_000_001, 6, 0) == 250_000
    assert sell_amount("100", 7, 0, 0) == 7


def test_sell_intro_leads_with_max_safe_and_drops_it_when_nothing_fits():
    a = blink.sell_intro_action("https://x", MINT, "PUNCH", 0.0123, 250_000, 1_234.0)
    labels = [x["label"] for x in a["links"]["actions"]]
    assert labels == ["Sell max safe ($1,234, ≤3%)", "Sell 25%", "Sell 50%", "Sell all"]
    assert a["links"]["actions"][0]["href"].endswith("?part=safe")
    assert all(x["type"] == "transaction" for x in a["links"]["actions"])
    assert "$1,234" in a["description"]
    none = blink.sell_intro_action("https://x", MINT, "PUNCH", 0.0123, 900, None)
    assert [x["label"] for x in none["links"]["actions"]][0] == "Sell 25%"
    one = blink.sell_intro_action("https://x", MINT, "PUNCH", 0.0123, 250_000, 300.0, 1.0)
    assert one["links"]["actions"][0]["label"] == "Sell max safe ($300, ≤1%)"
    assert one["links"]["actions"][0]["href"].endswith("?part=safe&budget=1")
    assert "at most 1%" in one["description"]


def test_sell_route_validates_part_and_account_and_chains_to_sold(monkeypatch, tmp_path):
    tx = blink.transaction_response("AQAB", "Sell", f"/api/actions/sold/{MINT}?sym=PUNCH")
    from app import main

    async def confirmed(rpc, sig):
        return "confirmed"

    monkeypatch.setattr(main, "confirm", confirmed)
    with client(monkeypatch, tmp_path, tx) as c:
        ok = c.post(f"/api/actions/sell/{MINT}?part=safe", json={"account": MINT})
        no_acc = c.post(f"/api/actions/sell/{MINT}?part=50", json={})
        bad_part = c.post(f"/api/actions/sell/{MINT}?part=33", json={"account": MINT})
        done = c.post(f"/api/actions/sold/{MINT}?sym=PUNCH", json={"account": MINT, "signature": "5" * 87})
    assert ok.json()["links"]["next"]["href"].startswith("/api/actions/sold/")
    assert no_acc.status_code == 400 and bad_part.status_code == 422
    assert done.json()["title"] == "Sold PUNCH"


def test_exit_leg_compounds_back_to_the_round_trip():
    import pytest
    from app.services.token import exit_leg
    leg = exit_leg(2.0, 10.0)
    assert (1 - 0.02) * (1 - leg / 100) == pytest.approx(0.90)
    assert exit_leg(0.0, 5.0) == pytest.approx(5.0)


USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"  # gitleaks:allow (public Solana mint address)


def test_stablecoins_are_not_offered_to_buy_or_sell(monkeypatch, tmp_path):
    r = report()
    r.token.mint, r.token.symbol = USDC_MINT, "USDC"
    assert "stablecoin" in blink.buy_block_reason(r)
    a = blink.intro_action("https://x", r)
    assert all(x["type"] != "transaction" for x in a["links"]["actions"])
    assert "stablecoin" in a["error"]["message"]
    with client(monkeypatch, tmp_path) as c:
        s = c.get(f"/api/actions/sell/{USDC_MINT}")
    assert s.status_code == 422 and "stablecoin" in s.json()["message"]


def test_small_prices_print_without_e_notation():
    assert blink._price(1.916e-06) == "$0.000001916"
    assert blink._price(0.0123) == "$0.01230"
    assert blink._price(2.5) == "$2.50"
