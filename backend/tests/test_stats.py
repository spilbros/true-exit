from app.services.stats import Stats


def test_rechecks_replace_the_wallet_figures_instead_of_adding():
    s = Stats(":memory:")
    s.record("A", 1000, 700, now=1)
    s.record("A", 1100, 800, now=2)
    s.record("B", 500, 500, now=3)
    s.record("C", 0, 0, now=4)  # empty wallets aren't counted
    assert s.summary() == {"wallets": 2, "checks": 3, "paper_usd": 1600, "lost_usd": 300, "since": 1,
                           "largest_gap_usd": 300}


def test_empty():
    assert Stats(":memory:").summary()["wallets"] == 0


def test_custody_wallets_stay_out_and_largest_gap_is_reported():
    s = Stats(":memory:")
    s.record("a", 30_000, 21_000)
    s.record("b", 5_000, 4_500)
    s.record("exchange", 3_000_000_000, 10_000_000)
    out = s.summary()
    assert out["wallets"] == 2 and out["paper_usd"] == 35_000 and out["largest_gap_usd"] == 9_000
