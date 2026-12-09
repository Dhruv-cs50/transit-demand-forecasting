"""Tests for scripts/calibrate_sarima_2026.py: the choice of k on hand-built rows, the pass rule,
the input checks, and that the committed docs/sarima_calibration_2026.json agrees with the
committed backtest CSV. The full rerun reads BART's 2026 workbooks if they are in data/raw/bart/
(gitignored) and data/actuals_2026.csv otherwise; a second rerun forces the CSV."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("calibrate_sarima_2026", ROOT / "scripts" / "calibrate_sarima_2026.py")
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)

COMMITTED = ROOT / "docs" / "sarima_calibration_2026.json"


def _rows(misses, window, model="SARIMA", n_stations=10) -> pd.DataFrame:
    """Rows with forecast 100 and band [90, 110]; row i's actual is 100 + misses[i], so it is
    covered at factor k exactly when |misses[i]| <= 10 k. Rows cycle over n_stations stations."""
    misses = np.asarray(misses, dtype=float)
    n = len(misses)
    return pd.DataFrame({"window": window, "station": [f"S{i % n_stations}" for i in range(n)],
                         "month": [f"m{i // n_stations}" for i in range(n)], "model": model,
                         "forecast": 100.0, "actual": 100.0 + misses, "lower": 90.0, "upper": 110.0})


# ── k and the pass rule ───────────────────────────────────────────────────────

def test_k_is_the_smallest_grid_value_reaching_80_percent_on_the_pooled_windows():
    # 30 rows per window; misses 0..29 tenths of a half-width spread over the three windows.
    misses = np.arange(90) / 90 * 20        # 0 .. 19.8 riders
    pooled = pd.concat([_rows(misses[i::3], w) for i, w in enumerate(cs.FIT_WINDOWS)])
    k = cs.fit_k(pooled)
    covered = lambda kk: (np.abs(misses) <= 10 * kk).mean() * 100
    assert covered(k) >= 80
    assert covered(round(k - 0.01, 2)) < 80


def test_no_k_when_the_grid_cannot_reach_80_percent():
    misses = [100.0] * 90                    # every actual is 10 half-widths away
    pooled = pd.concat([_rows(misses[i::3], w) for i, w in enumerate(cs.FIT_WINDOWS)])
    assert cs.fit_k(pooled) is None


@pytest.mark.parametrize("cov, ok", [(74.99, False), (75.0, True), (80.0, True), (85.0, True), (85.01, False)])
def test_pass_rule_is_75_to_85_inclusive(cov, ok):
    assert cs.passes(cov) is ok


def test_fit_windows_are_the_three_backtest_windows_and_2026_is_not_one():
    assert cs.FIT_WINDOWS == ["2024-H2", "2025-H1", "2025-H2"]
    assert cs.VALIDATION not in cs.FIT_WINDOWS


# ── 2026 rows and input checks ────────────────────────────────────────────────

def _table(p10=90.0, p50=100.0, p90=110.0, actual=100.0, stations=("A", "B"), months=("2026-01", "2026-02")):
    return pd.DataFrame([{"station_id": s, "month": m, "actual": actual, "p10": p10, "p50": p50, "p90": p90}
                         for s in stations for m in months])


def test_frozen_rows_maps_the_score_table_to_band_rows():
    rows = cs.frozen_rows(_table())
    assert list(rows[["forecast", "lower", "upper"]].iloc[0]) == [100.0, 90.0, 110.0]
    assert set(rows["station"]) == {"A", "B"} and (rows["window"] == cs.VALIDATION).all()


def test_frozen_rows_refuses_a_p50_outside_its_band():
    with pytest.raises(ValueError):
        cs.frozen_rows(_table(p10=101.0))


def _synthetic():
    """Backtest rows for two stations in three windows (SARIMA and Prophet), 2026 rows, and the
    published numbers they must reproduce."""
    stations = ["S0", "S1"]
    frames = []
    for w in cs.FIT_WINDOWS:
        for model in ("SARIMA", "Prophet"):
            frames.append(_rows([0, 2, 4, 6, 8, 12, 1, 3, 5, 15], w, model=model, n_stations=2))
    backtest_rows = pd.concat(frames, ignore_index=True)
    published = {"rows": [{"window": w, "model": m, "coverage_own_band": 80.0}
                          for w in cs.FIT_WINDOWS for m in ("SARIMA", "Prophet")]}
    t = pd.DataFrame([{"station_id": s, "month": f"2026-0{i}", "p10": 90.0, "p50": 100.0, "p90": 110.0,
                       "actual": 100.0 + a} for s in stations for i, a in zip((1, 2), (5, 9))])
    rows_2026 = cs.frozen_rows(t)
    score = {"overall": {"coverage_p10_p90_pct": 100.0},
             "by_month": {"2026-01": {"coverage_p10_p90_pct": 100.0}, "2026-02": {"coverage_p10_p90_pct": 100.0}}}
    return backtest_rows, rows_2026, published, score


def test_run_on_synthetic_rows():
    backtest_rows, rows_2026, published, score = _synthetic()
    out = cs.run(backtest_rows, rows_2026, published, score)
    # Misses 0..15 riders on a 10-rider half-width: 8 of 10 within 0.8 half-widths -> k = 0.80.
    assert out["k"] == 0.8
    assert out["fit"]["coverage_pct"] == 80.0
    # 2026 misses are 5 and 9 riders: at k = 0.8 only the 5s are covered (half of the rows).
    assert out["validation_2026"]["scaled"]["coverage_pct"] == 50.0
    assert out["pass"] is False


def test_run_stops_when_raw_2026_coverage_does_not_match_the_published_score():
    backtest_rows, rows_2026, published, score = _synthetic()
    score["overall"]["coverage_p10_p90_pct"] = 94.3
    with pytest.raises(RuntimeError):
        cs.run(backtest_rows, rows_2026, published, score)


def test_run_stops_when_the_station_sets_differ():
    backtest_rows, rows_2026, published, score = _synthetic()
    rows_2026.loc[rows_2026["station"] == "S1", "station"] = "S9"
    with pytest.raises(RuntimeError):
        cs.run(backtest_rows, rows_2026, published, score)


# ── The committed result ──────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def committed():
    return json.loads(COMMITTED.read_text(encoding="utf-8"))


def test_committed_k_is_reproduced_from_the_committed_backtest_csv(committed):
    rows = cs.bs.load_rows(cs.WINDOW_FORECASTS)
    sarima = rows[(rows["model"] == "SARIMA") & rows["window"].isin(cs.FIT_WINDOWS)]
    assert len(sarima) == committed["fit"]["rows"] == 900
    k = cs.fit_k(sarima)
    assert k == committed["k"]
    for w in committed["fit"]["by_window"]:
        sub = sarima[sarima["window"] == w["window"]]
        assert round(cs.bs.band_stats(sub, 1.0)["coverage_pct"], 2) == w["raw"]["coverage_pct"]
        assert round(cs.bs.band_stats(sub, k)["coverage_pct"], 2) == w["scaled"]["coverage_pct"]


def test_committed_pass_flag_follows_the_rule(committed):
    v = committed["validation_2026"]
    assert committed["pass"] is cs.passes(v["scaled"]["coverage_pct"])
    assert v["raw"]["coverage_pct"] == 94.33        # docs/frozen_2026_score.json: 94.3
    lo, hi = v["scaled"]["coverage_95ci_pct"]
    assert lo <= v["scaled"]["coverage_pct"] <= hi


def test_rerun_writes_the_committed_bytes(tmp_path):
    """The default run: the workbooks if present (checked against the CSV), otherwise the CSV."""
    out = tmp_path / "rerun.json"
    assert cs.main(["--out", str(out)]) == 0
    assert out.read_bytes() == COMMITTED.read_bytes()


def test_rerun_from_the_csv_alone_writes_the_committed_bytes(tmp_path):
    """No workbooks (as in the submission ZIP): data/actuals_2026.csv gives the same bytes."""
    out = tmp_path / "rerun.json"
    assert cs.main(["--workbooks", str(tmp_path / "no_workbooks"), "--out", str(out)]) == 0
    assert out.read_bytes() == COMMITTED.read_bytes()


def test_no_workbooks_and_no_csv_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="Neither"):
        cs.main(["--workbooks", str(tmp_path / "no_workbooks"),
                 "--actuals-csv", str(tmp_path / "missing.csv"), "--out", str(tmp_path / "out.json")])
