"""Live accuracy log: what gets scored, de-duplication, and the summary numbers."""

from app.schemas import JupiterCheck, SellQuote, Verification, VerifyRow
from app.services.live_accuracy import MIN_CHECKS, LiveAccuracy, comparisons, size_band, summarize

MINT = "6d9fD5SxvN4DAG4SHQD8pebm8TM6XeSbYezPDjdapump"
HOUR = 3600.0


def sell(model: float, jup: float | None, vs: str | None, paper: float = 1000.0, mint: str = MINT) -> SellQuote:
    diff = (model / jup - 1) * 100 if jup else None
    return SellQuote.model_construct(
        mint=mint, paper_usd=paper, confidence="high",
        jupiter=JupiterCheck(quote_usd=jup, model_usd=model, diff_pct=diff, flagged=False, vs_range=vs),
    )


def test_summarize_nearest_rank_p90_and_median():
    errors = [0.1 * i for i in range(1, 11)]  # 0.1 .. 1.0
    s = summarize(errors, [True] * 9 + [False])
    assert s == {"checks": 10, "in_range_pct": 90.0, "median_abs_err_pct": 0.55, "p90_abs_err_pct": 0.9}


def test_summarize_uses_absolute_errors():
    s = summarize([-2.0] * 5 + [1.0] * 5, [True] * 10)
    assert s["median_abs_err_pct"] == 1.5 and s["p90_abs_err_pct"] == 2.0


def test_too_few_checks_give_no_percentages():
    s = summarize([0.1] * (MIN_CHECKS - 1), [True] * (MIN_CHECKS - 1))
    assert s["checks"] == MIN_CHECKS - 1 and s["in_range_pct"] is None and s["median_abs_err_pct"] is None


def test_comparisons_score_the_raw_model_and_skip_missing_quotes():
    [c] = comparisons(sell(1010.0, 1000.0, "above"))
    assert c.kind == "sell" and round(c.error_pct, 6) == 1.0 and c.in_range is False
    assert comparisons(sell(1000.0, None, None)) == []  # no Jupiter route: nothing to score
    assert comparisons("not a report") == []


def test_verification_rows_are_logged():
    row = VerifyRow.model_construct(size_usd=100.0, model_usd=99.0, confidence="high", jupiter_usd=100.0,
                                    error_pct=-1.0, in_range=True)
    missing = VerifyRow.model_construct(size_usd=1000.0, model_usd=990.0, confidence="high", jupiter_usd=None,
                                        error_pct=None, in_range=None)
    v = Verification.model_construct(mint=MINT, rows=[row, missing])
    [c] = comparisons(v)
    assert c.in_range and c.error_pct == -1.0


def test_one_row_per_token_kind_size_band_and_hour():
    live = LiveAccuracy(":memory:")
    t0 = 1_000 * HOUR
    assert live.record(sell(1001.0, 1000.0, "inside"), now=t0) == 1
    assert live.record(sell(1002.0, 1000.0, "inside"), now=t0 + 60) == 0  # same hour, same band
    assert live.record(sell(1002.0, 1000.0, "inside", paper=50_000.0), now=t0 + 60) == 1  # other size band
    assert live.record(sell(1002.0, 1000.0, "inside"), now=t0 + HOUR) == 1  # next hour
    assert size_band(1000.0) != size_band(50_000.0)


def test_summary_window_and_cold_start():
    live = LiveAccuracy(":memory:")
    empty = live.summary("24h", now=0.0)
    assert empty["checks"] == 0 and empty["started_at"] is None and empty["in_range_pct"] is None

    t0 = 2_000 * HOUR
    for i in range(12):  # 12 tokens, one check each, all inside, error 0.5%
        live.record(sell(1005.0, 1000.0, "inside", mint=f"{MINT[:-2]}{i:02d}"), now=t0)
    live.record(sell(1100.0, 1000.0, "above", mint=MINT[:-2] + "zz"), now=t0 - 3 * 24 * HOUR)  # outside 24h

    day = live.summary("24h", now=t0 + 60)
    assert day["checks"] == 12 and day["in_range_pct"] == 100.0 and day["median_abs_err_pct"] == 0.5
    assert day["tokens"] == 12 and day["by_kind"]["sell"]["checks"] == 12
    assert day["started_at"] == t0 - 3 * 24 * HOUR  # first check ever, not first in window
    week = live.summary("7d", now=t0 + 60)
    assert week["checks"] == 13 and week["in_range_pct"] == round(100 * 12 / 13, 1)
