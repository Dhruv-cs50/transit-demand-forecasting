"""Known-answer tests for scripts/significance.py, plus a check against the committed data."""
import importlib.util
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.stats import wilcoxon

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("significance", ROOT / "scripts" / "significance.py")
sig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sig)


def test_wape_known_answer():
    # |110 - 100| + |180 - 200| = 30 out of 300 actual trips: 10%
    assert sig.wape([100, 200], [110, 180]) == pytest.approx(10.0)


@pytest.mark.parametrize("actual,forecast", [([0, 0], [1, 1]), ([], []), ([1], [1, 2]), ([1], [float("nan")])])
def test_wape_rejects_bad_input(actual, forecast):
    with pytest.raises(ValueError):
        sig.wape(actual, forecast)


def test_months_between_and_year_before():
    assert sig.months_between("2024-11", "2025-02") == ["2024-11", "2024-12", "2025-01", "2025-02"]
    assert sig.year_before("2025-07") == "2024-07"


def _toy_actuals():
    months = sig.months_between("2023-01", "2024-12")
    rows = [(s, m, base + 10 * i) for s, base in (("AA", 1000), ("BB", 50)) for i, m in enumerate(months)]
    return pd.DataFrame(rows, columns=["station_id", "month", "ridership"])


def test_persistence_carries_the_origin_month_forward():
    rows = sig.baseline_rows(_toy_actuals(), "2024-06", ["2024-07", "2024-12"])
    aa = rows[rows.station_id == "AA"].set_index("month")
    # 2024-06 is month index 17: 1000 + 170
    assert list(aa["Persistence"]) == [1170, 1170]
    assert list(aa["actual"]) == [1180, 1230]


def test_seasonal_naive_uses_the_same_month_last_year():
    rows = sig.baseline_rows(_toy_actuals(), "2024-06", ["2024-07"])
    bb = rows[rows.station_id == "BB"].iloc[0]
    assert bb["SeasonalNaive"] == 50 + 10 * 6  # 2023-07
    assert bb["actual"] == 50 + 10 * 18


def test_baseline_rows_fail_on_a_missing_month():
    with pytest.raises(KeyError):
        sig.baseline_rows(_toy_actuals(), "2024-06", ["2025-01"])


def test_station_wape_is_per_station_pooled():
    rows = pd.DataFrame({
        "station_id": ["A", "A", "B"],
        "actual": [100.0, 300.0, 10.0],
        "f": [110.0, 270.0, 15.0],
    })
    got = sig.station_wape(rows, "f")
    assert got["A"] == pytest.approx(40 / 400 * 100)
    assert got["B"] == pytest.approx(50.0)


def test_paired_wilcoxon_counts_and_matches_scipy():
    d = np.array([-5.0, -4.0, -3.0, -2.0, 1.0, -6.0, -7.0, 0.5])
    got = sig.paired_wilcoxon(d, method="exact")
    assert (got["n"], got["sarima_better"], got["comparator_better"], got["ties"]) == (8, 6, 2, 0)
    ref = wilcoxon(d, alternative="two-sided", method="exact")
    assert got["statistic"] == ref.statistic
    assert got["p_value"] == pytest.approx(ref.pvalue, rel=1e-3)


def test_paired_wilcoxon_all_one_sign_exact():
    # All 10 differences negative: the two-sided exact p is 2 / 2**10.
    got = sig.paired_wilcoxon(-np.arange(1, 11, dtype=float), method="exact")
    assert got["p_value"] == pytest.approx(2 / 2**10, rel=1e-3)


def test_committed_data_reproduces_the_published_figures():
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        result = sig.build()
    finally:
        os.chdir(cwd)
    by_window = {o["window"]: o for o in result["baselines_by_origin"]}
    assert by_window["2025-H2"]["persistence_wape_pct"] == 7.41
    assert by_window["2025-H2"]["seasonal_naive_wape_pct"] == 10.75
    assert by_window["2024-H2"]["seasonal_naive_wape_pct"] == 6.62
    assert by_window["2025-H1"]["seasonal_naive_wape_pct"] == 8.17
    test_wins = next(w for w in result["wins_by_window"] if w["window"] == "2025-H2")["sarima_beats"]
    assert (test_wins["Prophet"], test_wins["SeasonalNaive"]) == (46, 48)
    # The committed docs/significance.json is what the script writes.
    committed = json.loads((ROOT / "docs" / "significance.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(result))


def test_sign_test_known_answers():
    # 10 of 10 stations on one side: two-sided p = 2 / 2**10.
    assert sig.sign_test_p(10, 0) == pytest.approx(2 / 2**10, rel=1e-3)
    # 25 of 50: no evidence either way.
    assert sig.sign_test_p(25, 25) == pytest.approx(1.0)
    # 31 of 50, the test-window count against the pooled regression: about 0.12.
    assert sig.sign_test_p(31, 19) == pytest.approx(0.1189, abs=1e-4)


def _pooled_inputs():
    pooled = pd.read_csv(ROOT / "docs" / "pooled_forecasts.csv", dtype={"station": str})
    frame = pd.read_csv(ROOT / "docs" / "window_forecasts.csv", dtype={"station": str})
    published = json.loads((ROOT / "docs" / "pooled_baseline.json").read_text(encoding="utf-8"))
    return pooled, frame, published


def test_check_pooled_forecasts_accepts_the_committed_files():
    sig.check_pooled_forecasts(*_pooled_inputs())  # raises SystemExit on any mismatch


def test_check_pooled_forecasts_rejects_a_changed_forecast_or_name():
    pooled, frame, published = _pooled_inputs()
    worse = pooled.copy()
    worse.loc[worse["window"] == "2025-H2", "forecast"] *= 1.10  # a 10% over-forecast moves the WAPE
    with pytest.raises(SystemExit):
        sig.check_pooled_forecasts(worse, frame, published)
    renamed = pooled.assign(model="Pooled")
    with pytest.raises(SystemExit):
        sig.check_pooled_forecasts(renamed, frame, published)


def test_committed_pooled_tests_and_bonferroni_caveat():
    d = json.loads((ROOT / "docs" / "significance.json").read_text(encoding="utf-8"))
    pooled = json.loads((ROOT / "docs" / "pooled_baseline.json").read_text(encoding="utf-8"))
    want = {o["window"]: o["stations_sarima_beats_pooled"] for o in pooled["by_origin"]}
    got = {t["window"]: t for t in d["tests_by_window"] if t["comparison"] == "SARIMA vs pooled"}
    assert set(got) == {"2024-H2", "2025-H1", "2025-H2"}
    for window, t in got.items():
        s = t["station_level"]
        assert s["sarima_better"] == want[window] and s["n"] == 50 and s["method"] == "exact"
        assert t["sign_test_p_value"] == pytest.approx(
            sig.sign_test_p(s["sarima_better"], s["comparator_better"]))
    # The Bonferroni caveat counts the tests that are actually in tests_by_window.
    n = len(d["tests_by_window"])
    assert n == 12
    caveat = next(c for c in d["caveats"] if "Bonferroni" in c)
    assert f"holds {n} tests" in caveat and f"0.05 / {n} = {0.05 / n:.4f}" in caveat
