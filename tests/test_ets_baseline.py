"""Tests for scripts/ets_baseline.py: a synthetic seasonal series, tuning-window-only selection,
WAPE sanity, and the committed docs/ets_baseline.json's internal consistency."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from evaluation.metrics import wape as metric_wape

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ets_baseline", ROOT / "scripts" / "ets_baseline.py")
ets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ets)

CFG = yaml.safe_load((ROOT / "configs" / "model.yaml").read_text())


def _seasonal(n_months: int, base: float, start: str = "2022-01-01") -> pd.Series:
    """Upward trend times a fixed 12-month pattern, no noise."""
    t = np.arange(n_months)
    values = (base + 50 * t) * (1 + 0.2 * np.sin(2 * np.pi * t / 12))
    return pd.Series(values, index=pd.date_range(start, periods=n_months, freq="MS"))


def _store(stations=(("A", 10_000.0), ("B", 4_000.0), ("C", 25_000.0))) -> pd.DataFrame:
    """A feature-store-shaped frame, Jan 2022 to Dec 2025, with a little deterministic noise."""
    rng = np.random.default_rng(0)
    frames = []
    for sid, base in stations:
        y = _seasonal(48, base)
        y = y * (1 + rng.normal(0, 0.01, len(y)))
        frames.append(pd.DataFrame({"timestamp": y.index, "station_id": sid, "ridership": y.to_numpy()}))
    return pd.concat(frames, ignore_index=True)


# ── 1. Synthetic seasonal series ──────────────────────────────────────────────

@pytest.mark.parametrize("config", ets.CANDIDATES, ids=[c["name"] for c in ets.CANDIDATES])
def test_synthetic_seasonal_series_is_forecast_closely(config):
    full = _seasonal(42, 10_000.0)
    train, future = full.iloc[:36], full.iloc[36:]
    forecast, reason, _ = ets.fit_forecast(train, config, 6)
    assert reason is None
    ets_wape = metric_wape(future.to_numpy(), forecast)
    naive_wape = metric_wape(future.to_numpy(), train.to_numpy()[-12:][:6])
    assert ets_wape < 2.0
    assert ets_wape < naive_wape  # the trend is learned, which seasonal naive cannot do


def test_fit_failure_falls_back_to_seasonal_naive(monkeypatch):
    df = _store()
    window = ets.WINDOWS[0]

    def boom(y, config, horizon):
        return None, "raised RuntimeError: synthetic", 0
    monkeypatch.setattr(ets, "fit_forecast", boom)
    preds, failures, _ = ets.forecast_window(df, CFG, window, ets.CANDIDATES[0])
    assert len(failures) == 3 and preds["fallback"].all()
    train, test = ets.window_frames(df, CFG, window)
    naive = ets.benchmarks.seasonal_naive_forecast(train, test, "MS")
    merged = preds.merge(naive, on=["timestamp", "station_id"], suffixes=("", "_naive"))
    assert len(merged) == len(test)
    np.testing.assert_allclose(merged["p50"], merged["p50_naive"])


class _FakeES:
    """Stands in for ExponentialSmoothing; forecasts `values` or raises."""
    values = None

    def __init__(self, *args, **kwargs):
        pass

    def fit(self):
        if self.values is None:
            raise np.linalg.LinAlgError("synthetic")
        return self

    def forecast(self, horizon):
        return np.asarray(self.values, dtype=float)


@pytest.mark.parametrize("values,reason", [
    (None, "raised LinAlgError"),
    ([1.0, 2.0, np.nan, 4.0, 5.0, 6.0], "non-finite"),
    ([100.0, 100.0, -1.0, 100.0, 100.0, 100.0], "not positive"),
    ([100.0, 100.0, 100.0, 100.0, 100.0, 3_001.0], "3x the training maximum"),
])
def test_fallback_rule(monkeypatch, values, reason):
    import statsmodels.tsa.holtwinters as hw
    monkeypatch.setattr(hw, "ExponentialSmoothing", type("ES", (_FakeES,), {"values": values}))
    y = pd.Series(np.full(30, 1_000.0), index=pd.date_range("2022-01-01", periods=30, freq="MS"))
    forecast, why, _ = ets.fit_forecast(y, ets.CANDIDATES[0], 6)
    assert forecast is None and reason in why


def test_gap_in_training_months_is_refused():
    df = _store()
    df = df[~((df["station_id"] == "A") & (df["timestamp"] == "2023-03-01"))]
    train, _ = ets.window_frames(df, CFG, ets.WINDOWS[0])
    with pytest.raises(ValueError, match="contiguous"):
        ets.station_series(train, "A")


# ── 2. Selection uses only the tuning window ──────────────────────────────────

def test_selection_fits_only_at_the_tuning_origin(monkeypatch):
    seen = []
    real = ets.forecast_window

    def spy(df, cfg, window, config):
        seen.append(window["id"])
        return real(df, cfg, window, config)
    monkeypatch.setattr(ets, "forecast_window", spy)
    ets.select_config(_store(), CFG)
    assert seen == [ets.TUNING_WINDOW] * len(ets.CANDIDATES)


def test_selection_ignores_every_month_after_the_tuning_window():
    df = _store()
    chosen, table = ets.select_config(df, CFG)
    tuning = next(w for w in ets.WINDOWS if w["id"] == ets.TUNING_WINDOW)
    assert tuning["last_month"] == "2024-12"
    later = df["timestamp"] > pd.Timestamp("2024-12-31")
    scrambled = df.copy()
    scrambled.loc[later, "ridership"] *= 100  # 2025 rows become absurd
    chosen2, table2 = ets.select_config(scrambled, CFG)
    assert chosen2 == chosen
    assert [t["tuning_wape_unrounded"] for t in table2] == [t["tuning_wape_unrounded"] for t in table]


def test_selection_picks_lowest_tuning_wape_and_breaks_ties_by_order(monkeypatch):
    scores = {"trend=add, seasonal=add": 6.0, "trend=add damped, seasonal=add": 5.0,
              "trend=add, seasonal=mul": 5.0, "trend=add damped, seasonal=mul": 9.0}

    def fake_forecast(df, cfg, window, config):
        return pd.DataFrame({"name": [config["name"]]}), [], []

    def fake_score(df, cfg, window, preds, label=None):
        v = scores[preds["name"].iloc[0]]
        return {"wape": v, "wape_unrounded": v, "n": 300, "n_expected": 300}
    monkeypatch.setattr(ets, "forecast_window", fake_forecast)
    monkeypatch.setattr(ets, "score_window", fake_score)
    chosen, _ = ets.select_config(pd.DataFrame(), CFG)
    assert chosen["name"] == "trend=add damped, seasonal=add"


# ── 3. WAPE sanity ────────────────────────────────────────────────────────────

def test_wape_known_answer_through_the_published_scoring():
    # Two stations x six months; every forecast 10% high -> WAPE exactly 10%.
    df = _store(stations=(("A", 10_000.0), ("B", 4_000.0)))
    window = ets.WINDOWS[2]
    _, test = ets.window_frames(df, CFG, window)
    p50 = test["ridership"].to_numpy() * 1.1
    preds = pd.DataFrame({"timestamp": test["timestamp"].to_numpy(), "station_id": test["station_id"].to_numpy(),
                          "p10": p50, "p50": p50, "p90": p50})
    s = ets.score_window(df, CFG, window, preds)
    assert s["wape_unrounded"] == pytest.approx(10.0)
    assert s["wape"] == 10.0 and s["n"] == len(test) == 12


def test_wape_is_pooled_not_a_mean_of_station_percentages():
    # Station A: actual 1000, forecast 1100 (10%); station B: actual 10, forecast 20 (100%).
    # Pooled: (100 + 10) / 1010 = 10.89%, not the 55% a mean of percentages would give.
    t = pd.Timestamp("2025-07-01")
    test = pd.DataFrame({"timestamp": [t, t], "station_id": ["A", "B"], "ridership": [1000.0, 10.0]})
    preds = pd.DataFrame({"timestamp": [t, t], "station_id": ["A", "B"], "p50": [1100.0, 20.0]})
    assert ets.pooled_wape(test, preds) == pytest.approx(110 / 1010 * 100)


def test_negative_forecasts_are_clipped_before_scoring():
    t = pd.Timestamp("2025-07-01")
    test = pd.DataFrame({"timestamp": [t], "station_id": ["A"], "ridership": [100.0]})
    preds = pd.DataFrame({"timestamp": [t], "station_id": ["A"], "p50": [-50.0]})
    assert ets.pooled_wape(test, preds) == pytest.approx(100.0)


# ── 4. The committed output ───────────────────────────────────────────────────

def test_committed_json_is_consistent():
    path = ROOT / "docs" / "ets_baseline.json"
    if not path.exists():
        pytest.skip("docs/ets_baseline.json not generated")
    d = json.loads(path.read_text(encoding="utf-8"))
    cands = d["selection"]["candidates"]
    best = min(cands, key=lambda c: c["tuning_wape_unrounded"])
    assert d["selection"]["chosen"] == best["name"]
    assert [o["window"] for o in d["by_origin"]] == [w["id"] for w in ets.WINDOWS]
    assert all(o["n"] == 300 for o in d["by_origin"])
    rows = pd.DataFrame(d["test_window_forecasts"])
    assert len(rows) == 300 and rows["station_id"].nunique() == 50
    assert set(rows["month"]) == {f"2025-{m:02d}" for m in range(7, 13)}
    test = next(o for o in d["by_origin"] if o["window"] == "2025-H2")
    assert round(metric_wape(rows["actual"].to_numpy(), rows["p50"].to_numpy()), 2) == pytest.approx(
        test["ets_wape_pct"], abs=0.01)
    assert test["stations_sarima_beats_ets"] is not None
    for o in d["by_origin"]:
        if o["stations_sarima_beats_ets"] is not None:
            assert o["stations_sarima_beats_ets"] + o["stations_ets_beats_sarima"] <= 50


def test_earlier_window_counts_match_the_station_level_tests():
    """2024-H2 and 2025-H1 counts (from docs/window_forecasts.csv) equal docs/significance.json."""
    ets_path = ROOT / "docs" / "ets_baseline.json"
    sig_path = ROOT / "docs" / "significance.json"
    if not (ets_path.exists() and sig_path.exists() and (ROOT / "docs" / "window_forecasts.csv").exists()):
        pytest.skip("committed outputs not present")
    d = json.loads(ets_path.read_text(encoding="utf-8"))
    sig = json.loads(sig_path.read_text(encoding="utf-8"))
    want = {t["window"]: t["station_level"] for t in sig["tests_by_window"] if t["comparison"] == "SARIMA vs ETS"}
    for o in d["by_origin"]:
        if o["window"] == "2025-H2":
            continue
        assert o["stations_sarima_beats_ets"] == want[o["window"]]["sarima_better"]
        assert o["stations_ets_beats_sarima"] == want[o["window"]]["comparator_better"]
        assert "window_forecasts.csv" in o["stations_sarima_beats_ets_source"]


def test_saved_window_forecasts_is_none_without_the_csv(tmp_path):
    assert ets.saved_window_forecasts("2024-H2", "SARIMA", path=tmp_path / "missing.csv") is None


def test_saved_window_forecasts_reads_one_window_and_model(tmp_path):
    rows = [{"window": w, "station": str(s), "month": f"2024-{m:02d}", "model": model,
             "forecast": float(s * 100 + m), "actual": 1.0, "lower": "", "upper": ""}
            for w in ("2024-H2", "2025-H1") for model in ("SARIMA", "ETS")
            for s in range(50) for m in range(7, 13)]
    path = tmp_path / "wf.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    got = ets.saved_window_forecasts("2024-H2", "SARIMA", path=path)
    assert list(got.columns) == ["station_id", "month", "SARIMA"]
    assert len(got) == 300 and got["station_id"].nunique() == 50
    row = got[(got["station_id"] == "7") & (got["month"] == "2024-09")]
    assert row["SARIMA"].item() == 709.0
