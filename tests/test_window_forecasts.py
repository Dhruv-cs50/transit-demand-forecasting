"""Tests for scripts/window_forecasts.py and the per-window tests in scripts/significance.py.

Synthetic data only, except one check that the committed docs/window_forecasts.csv reproduces the
published numbers. No model is fitted: build_rows gets a stand-in forecaster.
"""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("window_forecasts", ROOT / "scripts" / "window_forecasts.py")
wf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wf)
sig = wf.significance

from models.baselines import benchmarks  # noqa: E402

WINDOW_IDS = [w["id"] for w in wf.WINDOWS]


def _store(n_stations: int = 3) -> pd.DataFrame:
    """Feature-store-shaped frame, Jan 2022 to Dec 2025: station k rides 1000 * (k + 1) + month index."""
    months = pd.date_range("2022-01-01", "2025-12-01", freq="MS")
    frames = [pd.DataFrame({"timestamp": months, "station_id": f"S{k:02d}",
                            "ridership": 1000.0 * (k + 1) + np.arange(len(months))})
              for k in range(n_stations)]
    return pd.concat(frames, ignore_index=True)


def _stub_forecaster(df, cfg, window, ets_cfg, scratch):
    """Every model forecasts actual * a model-specific factor; SARIMA, Prophet and seasonal naive
    have a band, ETS and persistence do not (as in the real run)."""
    _, test = wf.window_frames(df, cfg, window)
    factors = {"SARIMA": 1.01, "Prophet": 1.05, "SeasonalNaive": 0.9, "Persistence": 0.8, "ETS": 1.03}
    out = {}
    for model, f in factors.items():
        p = test[["timestamp", "station_id"]].copy()
        p["p50"] = test["ridership"].to_numpy() * f
        has_band = model in wf.BAND_MODELS
        p["p10"] = p["p50"] * 0.9 if has_band else np.nan
        p["p90"] = p["p50"] * 1.1 if has_band else np.nan
        out[model] = p
    return out


# ── Forecast rows ──────────────────────────────────────────────────────────────

def test_persistence_carries_the_origin_month_forward():
    df = _store()
    train, test = wf.window_frames(df, benchmarks.load_config(), wf.WINDOWS[0])  # origin 2024-06
    p = wf.persistence_forecast(train, test)
    s0 = p[p["station_id"] == "S00"]
    # 2024-06 is month index 29 from Jan 2022, so S00's origin value is 1000 + 29.
    assert len(s0) == 6 and (s0["p50"] == 1029.0).all()
    assert p["p10"].isna().all() and p["p90"].isna().all()


def test_window_rows_clip_at_zero_and_format_keys():
    test = pd.DataFrame({"timestamp": pd.to_datetime(["2025-07-01", "2025-08-01"]),
                         "station_id": ["12", "12"], "ridership": [100.0, 200.0]})
    preds = test[["timestamp", "station_id"]].assign(p10=np.nan, p50=[-5.0, 210.123], p90=np.nan)
    rows = wf.window_rows("2025-H2", test, preds, "ETS")
    assert list(rows.columns) == wf.COLUMNS
    assert list(rows["month"]) == ["2025-07", "2025-08"]
    assert list(rows["forecast"]) == [0.0, 210.12]
    assert rows["lower"].isna().all() and rows["upper"].isna().all()


def test_build_rows_shape_and_order():
    rows = wf.build_rows(_store(), benchmarks.load_config(), ets_cfg={}, forecaster=_stub_forecaster)
    assert len(rows) == 3 * 3 * 6 * len(wf.MODELS)  # windows x stations x months x models
    assert list(rows["window"].unique()) == WINDOW_IDS
    assert list(rows[rows["window"] == "2024-H2"]["model"].unique()) == wf.MODELS
    # SARIMA has a band, ETS does not.
    assert rows.loc[rows["model"] == "SARIMA", "lower"].notna().all()
    assert rows.loc[rows["model"] == "ETS", "lower"].isna().all()


# ── The hard check ─────────────────────────────────────────────────────────────

def _published_from(rows: pd.DataFrame) -> tuple[dict, dict, dict]:
    """Published-number dicts that agree with `rows`, in the shape of the three JSON files."""
    s = wf.window_summary(rows).set_index(["window", "model"])
    backtest = {"rows": [{"window": w, "model": m, "wape": s.loc[(w, m), "wape"],
                          "coverage_own_band": s.loc[(w, m), "coverage"],
                          "stations_sarima_beats": None if m == "SARIMA" else s.loc[(w, m), "sarima_beats"]}
                         for w in WINDOW_IDS for m in wf.BAND_MODELS]}
    ets_json = {"by_origin": [{"window": w, "ets_wape_pct": s.loc[(w, "ETS"), "wape"],
                               "stations_sarima_beats_ets": s.loc[(w, "ETS"), "sarima_beats"]} for w in WINDOW_IDS]}
    sig_json = {"baselines_by_origin": [{"window": w, "persistence_wape_pct": s.loc[(w, "Persistence"), "wape"]}
                                        for w in WINDOW_IDS]}
    return backtest, ets_json, sig_json


def test_check_published_passes_when_numbers_agree_and_names_a_difference():
    rows = wf.build_rows(_store(50), benchmarks.load_config(), ets_cfg={}, forecaster=_stub_forecaster)
    backtest, ets_json, sig_json = _published_from(rows)
    assert wf.check_published(rows, backtest, ets_json, sig_json) == []

    backtest["rows"][1]["wape"] += 0.01  # 2024-H2 Prophet
    sig_json["baselines_by_origin"][2]["persistence_wape_pct"] += 0.01  # 2025-H2 persistence
    problems = wf.check_published(rows, backtest, ets_json, sig_json)
    assert len(problems) == 2
    assert problems[0].startswith("2024-H2 Prophet: WAPE")
    assert problems[1].startswith("2025-H2 Persistence: WAPE")


def test_check_published_flags_missing_stations():
    rows = wf.build_rows(_store(50), benchmarks.load_config(), ets_cfg={}, forecaster=_stub_forecaster)
    backtest, ets_json, sig_json = _published_from(rows)
    short = rows[~((rows["window"] == "2025-H1") & (rows["model"] == "ETS") & (rows["station"] == "S00"))]
    problems = wf.check_published(short, backtest, ets_json, sig_json)
    assert any("2025-H1 ETS: 294 rows over 49 stations" in p for p in problems)


def test_committed_file_reproduces_the_published_numbers():
    rows = pd.read_csv(ROOT / "docs" / "window_forecasts.csv", dtype={"station": str})
    load = lambda p: json.loads((ROOT / p).read_text(encoding="utf-8"))  # noqa: E731
    assert wf.check_published(rows, load("website/data/backtest_windows.json"), load("docs/ets_baseline.json"),
                              load("docs/significance.json")) == []


# ── significance.window_station_tests ──────────────────────────────────────────

def _toy_frame(n_stations: int = 8) -> pd.DataFrame:
    """One window; SARIMA is off by 1%, every comparator by 5%, at every station."""
    rows = []
    for k in range(n_stations):
        for month in ("2025-07", "2025-08"):
            actual = 1000.0 + 100 * k
            for model, err in (("SARIMA", 0.01), ("Prophet", 0.05), ("ETS", 0.05), ("SeasonalNaive", 0.05)):
                rows.append(("2025-H2", f"S{k}", month, model, actual * (1 + err), actual))
    return pd.DataFrame(rows, columns=["window", "station", "month", "model", "forecast", "actual"])


def test_window_station_tests_all_one_sign():
    tests = sig.window_station_tests(_toy_frame(8), ["2025-H2"])
    assert [t["comparison"] for t in tests] == ["SARIMA vs Prophet", "SARIMA vs ETS", "SARIMA vs SeasonalNaive"]
    for t in tests:
        s = t["station_level"]
        assert (s["n"], s["sarima_better"], s["comparator_better"]) == (8, 8, 0)
        assert s["p_value"] == pytest.approx(2 / 2**8, rel=1e-3)  # exact two-sided, all 8 one sign


def test_window_station_tests_reject_a_missing_station():
    frame = _toy_frame(8)
    frame = frame[~((frame["model"] == "ETS") & (frame["station"] == "S3"))]
    with pytest.raises(ValueError):
        sig.window_station_tests(frame, ["2025-H2"])
