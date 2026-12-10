"""scripts/score_2026_alternatives.py: the other models scored on Jan-Jun 2026.

The BART workbooks are not in git, so these tests use the committed store with made-up 2026
rows, or small made-up tables checked by hand."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("score_2026_alternatives",
                                               REPO / "scripts" / "score_2026_alternatives.py")
alt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(alt)


def _fake_2026(committed: pd.DataFrame, value: float) -> pd.DataFrame:
    """Every committed station for Jan-Jun 2026, all with ridership `value`."""
    rows = [(s, pd.Timestamp(m + "-01")) for s in sorted(committed["station_id"].unique()) for m in alt.MONTHS]
    df = pd.DataFrame(rows, columns=["station_id", "period"])
    return df.assign(timestamp=df["period"], ridership=value)


@pytest.fixture(scope="module")
def committed() -> pd.DataFrame:
    df = pd.read_parquet(REPO / "data" / "processed" / "feature_store.parquet")
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df


@pytest.fixture(scope="module")
def cfg() -> dict:
    from models.baselines import benchmarks
    return benchmarks.load_config()


def test_models_are_given_blank_2026_rows(committed):
    df = alt.forecast_input(committed, _fake_2026(committed, 123.0))
    new = df[df["timestamp"] > pd.Timestamp("2025-12-01")]
    assert len(new) == 300 and new["ridership"].isna().all()
    assert len(df) == len(committed) + 300


def test_store_with_a_2026_month_is_refused(committed):
    leaked = pd.concat([committed, _fake_2026(committed, 1.0)], ignore_index=True)
    with pytest.raises(SystemExit, match="after Dec 2025"):
        alt.forecast_input(leaked, _fake_2026(committed, 1.0))


def test_forecasts_do_not_depend_on_2026_ridership(committed, cfg):
    """Even if the 2026 rows carried ridership, pooled and seasonal naive would not read it."""
    from models.baselines import benchmarks
    from models.baselines.backtest_windows import window_frames

    out = {}
    for value in (np.nan, 1e9):
        df = pd.concat([committed, _fake_2026(committed, value)], ignore_index=True)
        train, test = window_frames(df, cfg, alt.WINDOW)
        assert train["timestamp"].max() == pd.Timestamp("2025-12-01") and len(test) == 300
        p, _ = alt.pooled.forecast_window(df, cfg, alt.WINDOW, 1.0)
        sn = benchmarks.seasonal_naive_forecast(train, test, "MS")
        out[value] = (alt.as_rows(p, "Pooled"), alt.as_rows(sn, "SeasonalNaive"))
    for blank, poisoned in zip(*out.values()):
        pd.testing.assert_frame_equal(blank, poisoned)


def test_fixed_settings_are_the_2024H2_choices():
    lam, config = alt.fixed_settings()
    assert lam == 1.0
    assert config == {"name": "trend=add, seasonal=add", "trend": "add", "damped_trend": False, "seasonal": "add"}


# Two stations, two months. Each station's own WAPE:
#   AA: SARIMA 10 of 200 = 5%,   Pooled 4 of 200 = 2%    (Pooled better)
#   BB: SARIMA 10 of 400 = 2.5%, Pooled 30 of 400 = 7.5% (SARIMA better)
TOY = pd.DataFrame({
    "station_id": ["AA", "AA", "BB", "BB"],
    "month": ["2026-01", "2026-02", "2026-01", "2026-02"],
    "actual": [100.0, 100.0, 200.0, 200.0],
    "SARIMA": [110.0, 100.0, 190.0, 200.0],          # AA 5%, BB 2.5%
    "Pooled": [100.0, 104.0, 230.0, 200.0],          # AA 2%, BB 7.5%
})


def test_wape_and_station_wins_by_hand():
    r = alt.method_result(TOY, "Pooled")
    # |0| + |4| + |30| + |0| = 34 over 600
    assert r["wape_pct"] == round(34 / 600 * 100, 2)
    # Jan: 30 of 300; Feb: 4 of 300
    assert r["wape_pct_by_month"] == {"2026-01": 10.0, "2026-02": 1.33}
    # SARIMA better at BB, Pooled better at AA
    assert (r["stations_sarima_beats"], r["stations_beating_sarima"]) == (1, 1)
    assert "stations_sarima_beats" not in alt.method_result(TOY, "SARIMA")


def test_anchor_check_stops_on_a_mismatch():
    table = TOY.assign(SeasonalNaive=[90.0, 90.0, 180.0, 180.0], seasonal_naive_lookup=[90.0, 90.0, 180.0, 180.0])
    # Seasonal naive: 60 of 600 = 10%. SARIMA: 20 of 600 = 3.33%. SARIMA better at both stations.
    good = {"overall": {"seasonal_naive_wape_pct": 10.0, "sarima_wape_pct": 3.33},
            "by_month": {"2026-01": {"seasonal_naive_wape_pct": 10.0, "sarima_wape_pct": 6.67},
                         "2026-02": {"seasonal_naive_wape_pct": 10.0, "sarima_wape_pct": 0.0}},
            "stations_where_sarima_beats_seasonal_naive": 2}
    alt.check_anchors(table, good)
    with pytest.raises(SystemExit, match="WAPE"):
        alt.check_anchors(table, {**good, "overall": {"seasonal_naive_wape_pct": 12.56, "sarima_wape_pct": 3.33}})
    with pytest.raises(SystemExit, match="lookup"):
        alt.check_anchors(table.assign(seasonal_naive_lookup=[91.0, 90.0, 180.0, 180.0]), good)
    with pytest.raises(SystemExit, match="stations"):
        alt.check_anchors(table, {**good, "stations_where_sarima_beats_seasonal_naive": 48})


def test_committed_json():
    r = json.loads((REPO / "docs" / "alternatives_2026_score.json").read_text(encoding="utf-8"))
    assert r["label"] == alt.LABEL and r["label"].startswith("after the fact")
    assert r["window"]["n_rows"] == 300 and r["window"]["stations"] == 50
    res = r["results"]
    assert set(res) == {"SARIMA", *alt.METHODS}
    assert res["SARIMA"]["wape_pct"] == 4.21 and res["SeasonalNaive"]["wape_pct"] == 12.56
    for m in alt.METHODS:
        w = res[m]["wilcoxon_sarima_vs_this"]
        assert w["method"] == "exact" and w["n"] == 50
        assert w["sarima_better"] + w["comparator_better"] + w["ties"] == 50
        assert res[m]["stations_sarima_beats"] == w["sarima_better"]
        assert set(res[m]["wape_pct_by_month"]) == set(alt.MONTHS)
