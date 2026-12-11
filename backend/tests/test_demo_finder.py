import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.services import demo_finder as df
from app.services.demo_finder import Candidate, Holding, Scored, pick_examples


def scored(wallet, paper, receive, quoted=4, in_range=4, statuses=("analysed",), status_usd=0.0):
    holdings = [SimpleNamespace(status=s, paper_usd=status_usd, likely_spam=False) for s in statuses]
    report = SimpleNamespace(
        paper_usd=paper, receive_usd=receive, loss_usd=paper - receive,
        loss_pct=(1 - receive / paper) * 100, holdings=holdings,
    )
    return Scored(wallet, report, quoted, in_range)


def test_bot_like_wallet_holds_several_tokens_in_the_same_amount():
    same = Candidate("w", 1, [Holding("a", 55_880_000.12, 1, 1), Holding("b", 55_880_000.99, 1, 1)])
    human = Candidate("w", 1, [Holding("a", 1_234_567, 1, 1), Holding("b", 89_012, 1, 1)])
    assert same.bot_like and not human.bot_like


def test_pick_examples_one_per_scenario_then_the_rest():
    picks = pick_examples([
        scored("stuck", 30_000, 20_000),
        scored("blocked", 20_000, 18_000, statuses=("analysed", "not_tradable"), status_usd=500),
        scored("liquid", 30_000, 28_000),
        scored("other", 10_000, 9_500),
        scored("inaccurate", 30_000, 10_000, quoted=4, in_range=1),  # Jupiter mostly outside our range
        scored("broken", 30_000, 10_000, statuses=("analysed", "error")),
    ])
    assert [(e.wallet, e.scenario) for e in picks] == [
        ("stuck", "stuck"), ("blocked", "blocked"), ("liquid", "liquid"), ("other", None),
    ]
    assert picks[0].title and picks[0].loss_pct == 33.33


def test_examples_endpoint_serves_refreshed_file_else_builtin(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("EXAMPLES_REFRESH_HOURS", raising=False)
    from app.main import app
    with TestClient(app) as client:
        builtin = client.get("/api/examples").json()
        assert builtin["generated_at"] is None and len(builtin["examples"]) >= 3
        df.write_examples(tmp_path / "examples.json", pick_examples([scored("fresh", 30_000, 20_000)]))
        fresh = client.get("/api/examples").json()
        assert fresh["generated_at"] and fresh["examples"][0]["wallet"] == "fresh"
        (tmp_path / "examples.json").write_text("{broken")
        assert client.get("/api/examples").json()["generated_at"] is None  # falls back, never 500s
    assert json.loads(df.Path(df.__file__).parent.parent.joinpath("examples_default.json").read_text())


def test_accuracy_endpoint_serves_published_run(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app.main import app
    with TestClient(app) as client:
        d = client.get("/api/accuracy").json()
    assert d["counts"]["scored"] > 0 and 0 <= d["overall"]["in_range_pct"] <= 100
    assert sum(b["n"] for b in d["histogram"]) == d["counts"]["scored"]
