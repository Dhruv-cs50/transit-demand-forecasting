"""scripts/weekday_adjustment.py: SARIMA on trips per weekday, after the fact.

No SARIMA is fitted and the BART 2026 workbooks (not in git) are not read: the weekday counts are
checked against a calendar, the wrapper against a stand-in for run_arima_all_stations, run() with
a stand-in forecaster, main() without workbooks against data/actuals_2026.csv, and the committed
JSON against the published numbers."""

import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("weekday_adjustment", REPO / "scripts" / "weekday_adjustment.py")
wa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wa)


# ── Weekday counts ────────────────────────────────────────────────────────────

def test_weekday_counts_known_months():
    c = wa.weekday_counts("2025-01", "2026-06")
    # Mar 2026: 22 weekdays, no federal holiday. Mar 2025: 21.
    assert (c["2026-03"], c["2025-03"]) == (22, 21)
    # Jun 2026: 22 weekdays minus Juneteenth (Fri 19th) = 21. Jun 2025: 21 minus Juneteenth (Thu) = 20.
    assert (c["2026-06"], c["2025-06"]) == (21, 20)
    # Jan 2026: 22 weekdays minus New Year (Thu) and MLK (Mon 19th) = 20.
    assert c["2026-01"] == 20
    # Nov 2025: 20 weekdays minus Veterans Day (Tue) and Thanksgiving (Thu) = 18.
    assert c["2025-11"] == 18


def test_march_and_june_2026_have_one_more_weekday_january_and_may_one_fewer():
    c = wa.weekday_counts("2025-01", "2026-06")
    change = {m: c[m] - c[wa.sig.year_before(m)] for m in wa.sig.months_between("2026-01", "2026-06")}
    assert change == {"2026-01": -1, "2026-02": 0, "2026-03": 1, "2026-04": 0, "2026-05": -1, "2026-06": 1}


# ── The wrapper ───────────────────────────────────────────────────────────────

def test_wrapper_divides_before_the_fit_and_multiplies_after(monkeypatch, tmp_path):
    """The fit sees trips per weekday; the forecast comes back in trips."""
    import models.baselines.arima as arima
    seen = {}

    def fake_run(data, cfg, output_dir, train_cutoff, horizon_steps, freq):
        seen["data"] = data
        seen["output_dir"] = output_dir
        # "Forecast" Jan 2026 as 1,000 trips per weekday.
        return pd.DataFrame({"timestamp": [pd.Timestamp("2026-01-01")], "station_id": ["XX"], "p50": [1000.0]})

    monkeypatch.setattr(arima, "run_arima_all_stations", fake_run)
    df = pd.DataFrame({"timestamp": pd.to_datetime(["2025-03-01", "2025-06-01"]), "station_id": "XX",
                       "ridership": [2100.0, 4000.0]})
    cfg = {"data": {"resample_freq": "MS", "forecast_horizon_steps": 1}, "chronos2": {}}
    counts = wa.weekday_counts("2025-01", "2026-06")
    out = wa.sarima_forecast(df, cfg, wa.WINDOW_2026, counts, tmp_path)
    assert seen["data"]["ridership"].tolist() == [100.0, 200.0]          # 2100 / 21, 4000 / 20
    assert df["ridership"].tolist() == [2100.0, 4000.0]                   # the caller's frame is untouched
    assert seen["output_dir"] == tmp_path                                  # never the published outputs folder
    assert out.to_dict("records") == [{"station_id": "XX", "month": "2026-01", "forecast": 20000.0}]  # x 20
    plain = wa.sarima_forecast(df, cfg, wa.WINDOW_2026, None, tmp_path)
    assert seen["data"]["ridership"].tolist() == [2100.0, 4000.0]
    assert plain["forecast"].tolist() == [1000.0]


def test_back_transform_clips_at_zero():
    preds = pd.DataFrame({"timestamp": pd.to_datetime(["2026-03-01", "2026-06-01"]), "station_id": ["A", "A"],
                          "p50": [-5.0, 10.0]})
    out = wa.back_transform(preds, {"2026-03": 22, "2026-06": 21})
    assert out["forecast"].tolist() == [0.0, 210.0]


# ── run() with a stand-in forecaster ──────────────────────────────────────────

def test_run_with_stand_in_forecaster(monkeypatch):
    """Plain = the published rows; adjusted = the actuals (a perfect forecast). The run must pass its
    own published-WAPE checks, and the perfect forecast must win at every station."""
    monkeypatch.chdir(REPO)
    from models.baselines import benchmarks
    cfg = benchmarks.load_config()
    df = pd.read_parquet(REPO / "data" / "processed" / "feature_store.parquet")
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    saved = pd.read_csv(REPO / "docs" / "window_forecasts.csv", dtype={"station": str})
    backtest = json.loads((REPO / "website" / "data" / "backtest_windows.json").read_text())
    stations = sorted(saved["station"].unique())
    months = wa.sig.months_between("2026-01", "2026-06")

    # Made-up 2026: forecast 100 everywhere, actual 110 everywhere.
    payload = {"forecasts": {s: {m: {"p50": 100.0} for m in months} for s in stations}}
    actuals = pd.DataFrame([(s, pd.Timestamp(m + "-01"), 110.0) for s in stations for m in months],
                           columns=["station_id", "period", "ridership"])
    w26 = round(10 / 110 * 100, 2)
    frozen_score = {"overall": {"sarima_wape_pct": w26}, "by_month": {m: {"sarima_wape_pct": w26} for m in months}}

    def stand_in(store, cfg, window, divisor, scratch):
        if window["id"] == "2026-H1":
            value = 100.0 if divisor is None else 110.0
            return pd.DataFrame([(s, m, value) for s in stations for m in months],
                                columns=["station_id", "month", "forecast"])
        s = saved[(saved["window"] == window["id"]) & (saved["model"] == "SARIMA")]
        return pd.DataFrame({"station_id": s["station"], "month": s["month"],
                             "forecast": s["forecast"] if divisor is None else s["actual"]})

    report = wa.run(df, cfg, saved, backtest, frozen_score, payload, actuals, forecaster=stand_in)
    for wid, r in report["windows"].items():
        assert r["adjusted_wape_pct"] == 0.0
        assert r["stations_improved"] == 50 and r["stations_worse"] == 0
        assert r["wilcoxon"]["method"] == "exact"
    assert report["windows"]["2026-H1"]["plain_wape_pct"] == w26


def test_run_stops_when_the_plain_refit_does_not_reproduce_the_published_wape(monkeypatch):
    monkeypatch.chdir(REPO)
    from models.baselines import benchmarks
    saved = pd.read_csv(REPO / "docs" / "window_forecasts.csv", dtype={"station": str})
    backtest = json.loads((REPO / "website" / "data" / "backtest_windows.json").read_text())

    def off_by_ten_percent(store, cfg, window, divisor, scratch):
        s = saved[(saved["window"] == window["id"]) & (saved["model"] == "SARIMA")]
        return pd.DataFrame({"station_id": s["station"], "month": s["month"], "forecast": s["forecast"] * 1.1})

    df = pd.read_parquet(REPO / "data" / "processed" / "feature_store.parquet")
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    with pytest.raises(SystemExit, match="published"):
        wa.run(df, benchmarks.load_config(), saved, backtest, {}, {}, pd.DataFrame(), forecaster=off_by_ten_percent)


# ── Without the workbooks: data/actuals_2026.csv ──────────────────────────────

class _Stop(Exception):
    """Raised by the stand-in run() so main() stops before any SARIMA is fitted."""


def test_main_without_workbooks_reads_the_csv(monkeypatch, tmp_path):
    seen = {}

    def fake_run(*args, **kwargs):
        seen["actuals"] = args[-1]
        raise _Stop

    monkeypatch.setattr(wa, "run", fake_run)
    with pytest.raises(_Stop):
        wa.main(["--workbooks", str(tmp_path / "no_workbooks"), "--out", str(tmp_path / "out.json")])
    pd.testing.assert_frame_equal(seen["actuals"], wa.sf.actuals_from_csv(), check_exact=True)
    assert not (tmp_path / "out.json").exists()


def test_main_without_workbooks_or_csv_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="Neither"):
        wa.main(["--workbooks", str(tmp_path / "no_workbooks"),
                 "--actuals-csv", str(tmp_path / "missing.csv"), "--out", str(tmp_path / "out.json")])


# ── The committed JSON ────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def committed() -> dict:
    return json.loads((REPO / "docs" / "weekday_adjustment.json").read_text(encoding="utf-8"))


def test_committed_plain_wapes_are_the_published_ones(committed):
    backtest = json.loads((REPO / "website" / "data" / "backtest_windows.json").read_text())
    published = {r["window"]: r["wape"] for r in backtest["rows"] if r["model"] == "SARIMA"}
    frozen = json.loads((REPO / "docs" / "frozen_2026_score.json").read_text())
    for wid, r in committed["windows"].items():
        want = frozen["overall"]["sarima_wape_pct"] if wid == "2026-H1" else published[wid]
        assert r["plain_wape_pct"] == want == committed["plain_refit_wape_pct"][wid]
    for m, v in committed["windows"]["2026-H1"]["by_month"].items():
        assert v["plain_wape_pct"] == frozen["by_month"][m]["sarima_wape_pct"]


def test_committed_json_is_consistent(committed):
    assert committed["label"].startswith("after the fact")
    assert committed["weekdays_2026_minus_2025"] == {"2026-01": -1, "2026-02": 0, "2026-03": 1,
                                                     "2026-04": 0, "2026-05": -1, "2026-06": 1}
    assert committed["weekdays_by_month"] == {m: c for m, c in wa.weekday_counts("2025-01", "2026-06").items()}
    assert set(committed["windows"]) == {"2024-H2", "2025-H1", "2025-H2", "2026-H1"}
    for r in committed["windows"].values():
        assert r["n"] == 300 and r["stations_improved"] + r["stations_worse"] <= 50
        assert 0 < r["wilcoxon"]["p_value"] <= 1
