"""Tests for scripts/pooled_baseline.py: calendar-month year-over-year features, zero coefficients
reproduce seasonal naive, no target month after the origin in any fit, no later month changes a
forecast or the ridge choice, a synthetic growth panel, and the committed JSON's consistency."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from evaluation.metrics import wape as metric_wape

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pooled_baseline", ROOT / "scripts" / "pooled_baseline.py")
pooled = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pooled)

CFG = yaml.safe_load((ROOT / "configs" / "model.yaml").read_text())
STATIONS = (("A", 10_000.0, 0.10), ("B", 4_000.0, 0.02), ("C", 25_000.0, -0.04), ("D", 7_000.0, 0.06))


def _store(stations=STATIONS, start="2022-01-01", n_months=48, noise=0.01, seed=0) -> pd.DataFrame:
    """Feature-store-shaped frame: each station grows at its own yearly rate (log scale) on a fixed
    12-month pattern, with a little deterministic noise. Jan 2022 to Dec 2025 by default."""
    rng = np.random.default_rng(seed)
    t = np.arange(n_months)
    frames = []
    for sid, base, growth in stations:
        y = base * np.exp(growth * t / 12) * (1 + 0.2 * np.sin(2 * np.pi * t / 12))
        y = y * np.exp(rng.normal(0, noise, n_months))
        frames.append(pd.DataFrame({"timestamp": pd.date_range(start, periods=n_months, freq="MS"),
                                    "station_id": sid, "ridership": y}))
    return pd.concat(frames, ignore_index=True)


def _origin(window):
    return pd.Period(window["fit_through"], freq="M")


# ── 1. Features by calendar month ─────────────────────────────────────────────

def test_yoy_is_this_month_minus_the_same_month_last_year():
    df = _store()
    train, _ = pooled.window_frames(df, CFG, pooled.WINDOWS[0])
    logp = pooled.log_panel(train)
    g = pooled.yoy(logp)
    jan23, jan22 = pd.Period("2023-01", "M"), pd.Period("2022-01", "M")
    a = df[df["station_id"] == "A"].set_index("timestamp")["ridership"]
    assert g.at["A", jan23] == pytest.approx(np.log(a["2023-01-01"]) - np.log(a["2022-01-01"]))
    assert g[[pd.Period(f"2022-{m:02d}", "M") for m in range(1, 13)]].isna().all().all()


def test_gap_in_training_months_is_refused():
    df = _store()
    df = df[~((df["station_id"] == "A") & (df["timestamp"] == "2023-03-01"))]
    train, _ = pooled.window_frames(df, CFG, pooled.WINDOWS[0])
    with pytest.raises(ValueError, match="contiguous"):
        pooled.log_panel(train)


def test_pre_2022_rows_never_enter_the_features():
    # A 2019 block (as in the real store) sits before data.train_start and must not be paired with 2022.
    df = pd.concat([_store(start="2019-01-01", n_months=12), _store()], ignore_index=True)
    df.loc[df["timestamp"] < "2020-01-01", "ridership"] *= 3
    train, _ = pooled.window_frames(df, CFG, pooled.WINDOWS[0])
    rows = pooled.design_rows(train, _origin(pooled.WINDOWS[0]), 1)
    assert str(rows["t"].min()) == "2023-03"  # first YoY 2023-01, plus two more lags


# ── 2. Zero coefficients are seasonal naive ───────────────────────────────────

@pytest.mark.parametrize("window", pooled.WINDOWS, ids=[w["id"] for w in pooled.WINDOWS])
def test_zero_coefficients_reproduce_seasonal_naive(window):
    df = _store()
    zero = {h: np.zeros(len(pooled.FEATURES)) for h in range(1, 7)}
    preds, _ = pooled.forecast_window(df, CFG, window, 0.0, coefs=zero)
    train, test = pooled.window_frames(df, CFG, window)
    naive = pooled.benchmarks.seasonal_naive_forecast(train, test, "MS")
    m = preds.merge(naive, on=["timestamp", "station_id"], suffixes=("", "_naive"), validate="one_to_one")
    assert len(m) == len(test) == 24
    np.testing.assert_allclose(m["p50"], m["p50_naive"], rtol=1e-12)


# ── 3. No leakage ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("window", pooled.WINDOWS, ids=[w["id"] for w in pooled.WINDOWS])
def test_no_target_month_after_the_origin_is_used_in_fitting(window):
    df = _store()
    train, _ = pooled.window_frames(df, CFG, window)
    origin = _origin(window)
    for h in range(1, 7):
        rows = pooled.design_rows(train, origin, h)
        assert len(rows) > 0
        assert rows["target_month"].max() <= origin
        assert (rows["target_month"] == rows["t"] + h).all()
    # The fit itself, through the full path, reports the same bound.
    _, fit = pooled.forecast_window(df, CFG, window, 1.0)
    assert all(pd.Period(v["last_target_month"], "M") <= origin for v in fit["training_rows"].values())


def test_design_rows_bound_holds_even_if_later_months_are_passed_in():
    # Hand design_rows the whole store, not just window_frames' train: the bound must still hold.
    df = _store()
    origin = _origin(pooled.WINDOWS[0])
    for h in range(1, 7):
        assert pooled.design_rows(df, origin, h)["target_month"].max() <= origin


@pytest.mark.parametrize("window", pooled.WINDOWS, ids=[w["id"] for w in pooled.WINDOWS])
def test_months_after_the_origin_do_not_change_the_forecast(window):
    df = _store()
    preds, fit = pooled.forecast_window(df, CFG, window, 1.0)
    later = df["timestamp"] > pd.Timestamp(window["fit_through"])
    scrambled = df.copy()
    scrambled.loc[later, "ridership"] *= 100
    preds2, fit2 = pooled.forecast_window(scrambled, CFG, window, 1.0)
    np.testing.assert_array_equal(preds["p50"].to_numpy(), preds2["p50"].to_numpy())
    for h in fit["coefficients"]:
        np.testing.assert_array_equal(fit["coefficients"][h], fit2["coefficients"][h])


def test_ridge_choice_ignores_every_month_after_the_tuning_window():
    df = _store()
    lam, table = pooled.select_lambda(df, CFG)
    tuning = next(w for w in pooled.WINDOWS if w["id"] == pooled.TUNING_WINDOW)
    assert tuning["last_month"] == "2024-12"
    scrambled = df.copy()
    scrambled.loc[df["timestamp"] > pd.Timestamp("2024-12-31"), "ridership"] *= 100
    lam2, table2 = pooled.select_lambda(scrambled, CFG)
    assert lam2 == lam
    assert [t["tuning_wape_unrounded"] for t in table2] == [t["tuning_wape_unrounded"] for t in table]


def test_selection_fits_only_at_the_tuning_origin(monkeypatch):
    seen = []
    real = pooled.forecast_window

    def spy(df, cfg, window, lam, coefs=None):
        seen.append(window["id"])
        return real(df, cfg, window, lam, coefs)
    monkeypatch.setattr(pooled, "forecast_window", spy)
    pooled.select_lambda(_store(), CFG)
    assert seen == [pooled.TUNING_WINDOW] * len(pooled.RIDGE_GRID)


def test_selection_breaks_ties_toward_the_smaller_lambda(monkeypatch):
    scores = {0.0: 6.0, 0.1: 5.0, 1.0: 5.0, 10.0: 5.5, 100.0: 9.0}
    monkeypatch.setattr(pooled, "forecast_window", lambda df, cfg, w, lam, coefs=None: (lam, {}))
    monkeypatch.setattr(pooled.ets, "score_window",
                        lambda df, cfg, w, lam, label=None: {"wape": scores[lam], "wape_unrounded": scores[lam]})
    lam, _ = pooled.select_lambda(pd.DataFrame(), CFG)
    assert lam == 0.1


# ── 4. The regression ─────────────────────────────────────────────────────────

def test_fit_ridge_zero_lambda_is_ordinary_least_squares():
    rng = np.random.default_rng(1)
    X = np.column_stack([np.ones(200), rng.normal(size=(200, 3))])
    y = X @ np.array([0.5, 1.0, -2.0, 0.3]) + rng.normal(0, 0.1, 200)
    np.testing.assert_allclose(pooled.fit_ridge(X, y, 0.0), np.linalg.lstsq(X, y, rcond=None)[0])


def test_ridge_shrinks_slopes_but_not_the_intercept():
    rng = np.random.default_rng(2)
    X = np.column_stack([np.ones(200), rng.normal(size=(200, 3))])
    y = 3.0 + X[:, 1:] @ np.array([1.0, -2.0, 0.3])
    coef = pooled.fit_ridge(X, y, 1e9)
    np.testing.assert_allclose(coef[1:], 0, atol=1e-5)
    assert coef[0] == pytest.approx(y.mean(), rel=1e-3)


def test_synthetic_growth_panel_is_forecast_better_than_seasonal_naive():
    # Each station keeps its own growth rate; one pooled set of coefficients must carry it forward.
    df = _store()
    window = pooled.WINDOWS[2]
    preds, _ = pooled.forecast_window(df, CFG, window, 0.0)
    train, test = pooled.window_frames(df, CFG, window)
    naive = pooled.benchmarks.seasonal_naive_forecast(train, test, "MS")
    s_pooled = pooled.ets.pooled_wape(test, preds)
    s_naive = pooled.ets.pooled_wape(test, naive)
    assert s_pooled < 2.0
    assert s_pooled < s_naive / 2


def test_bias_sign_convention():
    assert pooled.bias_pct([100.0, 100.0], [110.0, 100.0]) == pytest.approx(5.0)
    assert pooled.bias_pct([100.0], [90.0]) == pytest.approx(-10.0)


# ── 5. The committed output ───────────────────────────────────────────────────

def test_committed_json_is_consistent():
    path = ROOT / "docs" / "pooled_baseline.json"
    if not path.exists():
        pytest.skip("docs/pooled_baseline.json not generated")
    d = json.loads(path.read_text(encoding="utf-8"))
    cands = d["selection"]["candidates"]
    best = min(cands, key=lambda c: (c["tuning_wape_unrounded"], c["ridge_lambda"]))
    assert d["selection"]["chosen_ridge_lambda"] == best["ridge_lambda"]
    assert [o["window"] for o in d["by_origin"]] == [w["id"] for w in pooled.WINDOWS]
    assert all(o["n"] == 300 for o in d["by_origin"])
    for o in d["by_origin"]:
        for v in o["training_rows_by_horizon"].values():
            assert v["last_target_month"] <= o["origin"]
            assert v["first_t"] == "2023-03"
    tuning = next(o for o in d["by_origin"] if o["window"] == pooled.TUNING_WINDOW)
    assert tuning["pooled_wape_pct"] == best["tuning_wape"]
    rows = pd.DataFrame(d["test_window_forecasts"])
    assert len(rows) == 300 and rows["station_id"].nunique() == 50
    assert set(rows["month"]) == {f"2025-{m:02d}" for m in range(7, 13)}
    test = next(o for o in d["by_origin"] if o["window"] == "2025-H2")
    assert round(metric_wape(rows["actual"].to_numpy(), rows["p50"].to_numpy()), 2) == pytest.approx(
        test["pooled_wape_pct"], abs=0.01)
    assert test["stations_sarima_beats_pooled"] + test["stations_pooled_beats_sarima"] <= 50
    for o in d["by_origin"]:
        if o["stations_sarima_beats_pooled"] is not None:
            assert o["stations_sarima_beats_pooled"] + o["stations_pooled_beats_sarima"] <= 50
            assert 0 <= o["stations_pooled_beats_ets"] <= 50


def test_earlier_window_counts_are_filled_from_the_saved_forecasts():
    path = ROOT / "docs" / "pooled_baseline.json"
    if not (path.exists() and (ROOT / "docs" / "window_forecasts.csv").exists()):
        pytest.skip("committed outputs not present")
    d = json.loads(path.read_text(encoding="utf-8"))
    for o in d["by_origin"]:
        assert o["stations_sarima_beats_pooled"] is not None
        if o["window"] != "2025-H2":
            assert "window_forecasts.csv" in o["stations_sarima_beats_pooled_source"]
            assert o["sarima_bias_pct"] is None  # SARIMA's bias is still reported on the test window only


# ── 6. Per-station-month forecasts for scripts/significance.py ────────────────

def test_forecast_csv_rows_match_the_window_forecasts_layout():
    df = _store()
    window = pooled.WINDOWS[0]
    preds, _ = pooled.forecast_window(df, CFG, window, 1.0)
    rows = pooled.forecast_csv_rows(df, CFG, window, preds)
    header = (ROOT / "docs" / "window_forecasts.csv").read_text(encoding="utf-8").splitlines()[0]
    assert list(rows.columns) == pooled.CSV_COLUMNS == header.split(",")
    assert len(rows) == 4 * 6 and (rows["window"] == window["id"]).all() and (rows["model"] == "pooled").all()
    assert rows["lower"].isna().all() and rows["upper"].isna().all()
    assert list(rows["station"]) == sorted(rows["station"])  # sorted by station, then month
    # Forecasts are the model's p50 rounded to 2 decimals, matched on station and month.
    p = preds.assign(station=preds["station_id"].astype(str),
                     month=pd.to_datetime(preds["timestamp"]).dt.strftime("%Y-%m"))
    m = rows.merge(p, on=["station", "month"], validate="one_to_one")
    np.testing.assert_array_equal(m["forecast"], m["p50"].round(2))
    # The band columns are written as empty fields.
    assert rows.to_csv(index=False, lineterminator="\n").splitlines()[1].endswith(",,")


def test_committed_forecast_csv_reproduces_the_json():
    csv, js = ROOT / "docs" / "pooled_forecasts.csv", ROOT / "docs" / "pooled_baseline.json"
    if not (csv.exists() and js.exists()):
        pytest.skip("committed outputs not present")
    rows = pd.read_csv(csv, dtype={"station": str})
    d = json.loads(js.read_text(encoding="utf-8"))
    assert len(rows) == 900 and set(rows["model"]) == {"pooled"}
    for o in d["by_origin"]:
        g = rows[rows["window"] == o["window"]]
        assert len(g) == 300 and g["station"].nunique() == 50
        assert round(metric_wape(g["actual"].to_numpy(), g["forecast"].to_numpy()), 2) == o["pooled_wape_pct"]
    # On the test window the CSV and the JSON's test_window_forecasts hold the same numbers.
    test = rows[rows["window"] == "2025-H2"].rename(columns={"station": "station_id"})
    saved = pd.DataFrame(d["test_window_forecasts"]).assign(station_id=lambda f: f["station_id"].astype(str))
    m = test.merge(saved, on=["station_id", "month"], validate="one_to_one")
    assert len(m) == 300
    np.testing.assert_array_equal(m["forecast"], m["p50"])
    np.testing.assert_array_equal(m["actual_x"], m["actual_y"])
