"""scripts/wape_difference_ci.py: bootstrap intervals on the pooled WAPE difference."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("wape_difference_ci", REPO / "scripts" / "wape_difference_ci.py")
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)


def _rows():
    """Two stations, two months each. Station A: actual 100, SARIMA misses by 10, comparator by 20.
    Station B: actual 300, SARIMA misses by 30, comparator by 0."""
    return pd.DataFrame({"station": ["A", "A", "B", "B"], "month": ["m1", "m2", "m1", "m2"],
                         "actual": [100.0, 100.0, 300.0, 300.0],
                         "sarima": [110.0, 90.0, 330.0, 270.0],
                         "comparator": [120.0, 80.0, 300.0, 300.0]})


def test_per_station_sums_keep_each_stations_months_together():
    abs_s, abs_c, actual = ci.per_station_sums(_rows(), ["B", "A"])
    assert abs_s.tolist() == [60.0, 20.0] and abs_c.tolist() == [0.0, 40.0] and actual.tolist() == [600.0, 200.0]


def test_difference_known_answer():
    abs_s, abs_c, actual = ci.per_station_sums(_rows(), ["A", "B"])
    # All stations: (80 - 40) / 800 * 100 = +5 pp (SARIMA worse, because it loses the big station).
    assert ci.wape_difference(abs_s, abs_c, actual) == pytest.approx(5.0)
    # Resamples: {A, A} -> (40 - 80) / 400 = -10; {B, B} -> +10; {A, B} -> +5.
    draws = np.array([[0, 0], [1, 1], [0, 1]])
    assert ci.wape_difference(abs_s, abs_c, actual, draws).tolist() == pytest.approx([-10.0, 10.0, 5.0])


def test_missing_station_is_an_error():
    with pytest.raises(ValueError):
        ci.per_station_sums(_rows(), ["A", "B", "C"])


def test_paired_rows_rejects_different_actuals():
    frame = pd.DataFrame({"window": "W", "station": ["A", "A"], "month": ["m1", "m1"],
                          "model": ["SARIMA", "ETS"], "forecast": [1.0, 2.0], "actual": [10.0, 11.0]})
    with pytest.raises(ValueError):
        ci.paired_rows(frame, "W", "ETS")


@pytest.fixture(scope="module")
def rebuilt():
    import os
    old = os.getcwd()
    os.chdir(REPO)  # significance.py's checks read website/data relative to the repository root
    try:
        return ci.run(ci.load_frame())
    finally:
        os.chdir(old)


def test_rebuild_equals_committed_json_byte_for_byte(rebuilt):
    text = json.dumps(rebuilt, indent=2, ensure_ascii=False) + "\n"
    assert text == (REPO / "docs" / "wape_difference_ci.json").read_text(encoding="utf-8")


def test_point_estimates_are_the_published_wape_differences(rebuilt):
    backtest = json.loads((REPO / "website" / "data" / "backtest_windows.json").read_text())
    published = {(r["window"], r["model"]): r["wape"] for r in backtest["rows"]}
    names = {"Prophet": "Prophet", "seasonal naive": "SeasonalNaive"}
    for r in rebuilt["results"]:
        assert r["sarima_wape_pct"] == published[(r["window"], "SARIMA")]
        if r["comparator"] in names:
            assert r["comparator_wape_pct"] == published[(r["window"], names[r["comparator"]])]
        assert r["ci95_pp"][0] <= r["difference_pp"] <= r["ci95_pp"][1]
    assert len(rebuilt["results"]) == 12
    assert rebuilt["bootstrap"] == {"resamples": 2000, "seed": 163, "unit": "station (all its months together)"}
