"""scripts/score_2026_h2.py: Jul-Nov 2026 from a June 2026 origin, persistence on Jan-Jun 2026 and
the growth flag at the Dec 2025 origin.

SARIMA and Prophet are not refit here (they are slow, and a refit on another platform can move a
digit). The parts with no fitting (seasonal naive, persistence, pooled, the growth flag) are
recomputed from the committed store and data/actuals_2026.csv and must match the committed JSON."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("score_2026_h2", REPO / "scripts" / "score_2026_h2.py")
h2s = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h2s)

EXACT_LABEL = ("scored after the data arrived (Dec 9); not frozen in advance; settings unchanged from "
               "the Dec 2025 configuration")


def _doc(name: str) -> dict:
    return json.loads((REPO / "docs" / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def committed() -> pd.DataFrame:
    df = pd.read_parquet(REPO / "data" / "processed" / "feature_store.parquet")
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df


@pytest.fixture(scope="module")
def cfg() -> dict:
    from models.baselines import benchmarks
    return benchmarks.load_config()


@pytest.fixture(scope="module")
def actuals() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(Jan-Jun, Jul-Nov) 2026 from the committed CSV."""
    return (h2s.sf.actuals_from_csv(h2s.sf.ACTUALS_CSV, h2s.H1_MONTHS),
            h2s.sf.actuals_from_csv(h2s.sf.ACTUALS_CSV, h2s.H2_MONTHS))


# ── Honesty label ──────────────────────────────────────────────────────────────

def test_label_is_in_the_script_and_every_output():
    assert h2s.LABEL == EXACT_LABEL
    assert "not frozen in advance" in " ".join(h2s.__doc__.lower().split())
    for name in (h2s.OUT_H2, h2s.OUT_PERSISTENCE):
        r = _doc(name)
        assert r["label"] == EXACT_LABEL and EXACT_LABEL in r["caveats"]
    assert "after the Jan-Jun 2026 errors were known" in _doc(h2s.OUT_GROWTH)["label"]


# ── Structure of docs/score_2026_h2.json ───────────────────────────────────────

def test_h2_json_structure(cfg):
    r = _doc(h2s.OUT_H2)
    assert r["window"]["n_rows"] == 250 and r["window"]["stations"] == 50
    assert r["window"]["months"] == ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
    res = r["results"]
    assert set(res) == {"SARIMA", *h2s.METHODS_H2}
    for m, v in res.items():
        assert set(v["wape_pct_by_month"]) == set(h2s.H2_MONTHS)
        if m == "SARIMA":
            continue
        w = v["wilcoxon_sarima_vs_this"]
        assert w["method"] == "exact" and w["n"] == 50
        assert w["sarima_better"] + w["comparator_better"] + w["ties"] == 50
        assert v["stations_sarima_beats"] == w["sarima_better"]
    band = r["sarima_band"]
    assert band["raw"]["k"] == 1.0
    assert band["width_factor"]["k"] == cfg["interval_scale"]["SARIMA"]["k"] == 0.75
    # Narrowing the band can only lose coverage.
    assert band["width_factor"]["coverage_pct"] <= band["raw"]["coverage_pct"]
    assert len(r["sarima_by_station"]) == 50
    worst = [w["sarima_wape_pct"] for w in r["sarima_worst_5_stations"]]
    assert len(worst) == 5 and worst == sorted(worst, reverse=True)
    assert worst[0] == max(v["sarima_wape_pct"] for v in r["sarima_by_station"].values())


def test_unfitted_methods_reproduce_the_committed_h2_numbers(committed, cfg, actuals):
    """Seasonal naive, persistence and pooled have no randomness: recompute them exactly."""
    h1, h2 = actuals
    df = h2s.h2_input(committed, h1, h2)
    train, test = h2s.window_frames(df, cfg, h2s.WINDOW_H2)
    assert train["timestamp"].max() == pd.Timestamp("2026-06-01")
    assert len(test) == 250 and test["ridership"].isna().all()
    sn = h2s.alt.as_rows(h2s.benchmarks.seasonal_naive_forecast(train, test, "MS"), "SeasonalNaive")
    pe = h2s.alt.as_rows(h2s.wf.persistence_forecast(train, test), "Persistence")
    po = h2s.alt.as_rows(h2s.alt.pooled.forecast_window(df, cfg, h2s.WINDOW_H2, 1.0)[0], "Pooled")
    table = h2s.actual_rows(h2)
    for rows in (sn, pe, po):
        table = table.merge(rows, on=["station_id", "month"], validate="one_to_one")
    res = _doc(h2s.OUT_H2)["results"]
    for m in ("SeasonalNaive", "Persistence", "Pooled"):
        assert round(h2s.sig.wape(table["actual"], table[m]), 2) == res[m]["wape_pct"]


def test_h2_forecasts_do_not_read_jul_nov_ridership(committed, cfg, actuals):
    h1, h2 = actuals
    out = []
    for value in (np.nan, 1e9):
        df = pd.concat([committed, h1, h2s.alt.blank_2026_rows(h2).assign(ridership=value)], ignore_index=True)
        train, test = h2s.window_frames(df, cfg, h2s.WINDOW_H2)
        out.append((h2s.alt.as_rows(h2s.wf.persistence_forecast(train, test), "P"),
                    h2s.alt.as_rows(h2s.alt.pooled.forecast_window(df, cfg, h2s.WINDOW_H2, 1.0)[0], "Pooled")))
    for blank, poisoned in zip(*out):
        pd.testing.assert_frame_equal(blank, poisoned)


# ── docs/persistence_2026h1.json and docs/growth_flag_2026.json: exact rerun ──

def test_persistence_json_is_reproduced_byte_for_byte(committed, cfg, actuals):
    h1, _ = actuals
    payload = json.loads(h2s.sf.ff.OUT_JSON.read_text())
    frozen, alternatives = _doc("frozen_2026_score.json"), _doc("alternatives_2026_score.json")
    texts = [h2s.render(h2s.persistence_report(h2s.persistence_table(committed, h1, cfg, payload),
                                               frozen, alternatives)) for _ in range(2)]
    assert texts[0] == texts[1] == (REPO / "docs" / h2s.OUT_PERSISTENCE).read_text(encoding="utf-8")
    r = json.loads(texts[0])
    assert set(r["results"]) == {"SARIMA", "Persistence"} and r["window"]["n_rows"] == 300
    assert r["results"]["SARIMA"]["wape_pct"] == frozen["overall"]["sarima_wape_pct"]
    assert r["results"]["Persistence"]["wilcoxon_sarima_vs_this"]["n"] == 50


def test_growth_json_is_reproduced_byte_for_byte(committed):
    frozen = _doc("frozen_2026_score.json")
    texts = [h2s.render(h2s.growth_report(committed, frozen)) for _ in range(2)]
    assert texts[0] == texts[1] == (REPO / "docs" / h2s.OUT_GROWTH).read_text(encoding="utf-8")
    r = json.loads(texts[0])
    assert r["origin"] == "2025-12" and len(r["stations"]) == 50
    assert [w["station_id"] for w in r["h1_2026_worst_5"]][:3] == ["SO", "ML", "OA"]
    for s, v in r["flagged"].items():
        assert v["flagged"] and abs(v["z"]) > 2
        assert v["h1_2026_wape_rank_of_50"] == r["stations"][s]["h1_2026_wape_rank_of_50"]


def test_growth_json_leaves_the_june_2025_file_alone():
    old = _doc("growth_flag_check.json")
    assert old["origin"] == "2025-06"


# ── Small pure parts ───────────────────────────────────────────────────────────

def test_scale_check_refuses_daily_units(committed, actuals):
    h1, _ = actuals
    assert set(h2s.check_scale(committed, h1)) == set(h2s.H1_MONTHS)
    with pytest.raises(SystemExit, match="units"):
        h2s.check_scale(committed, h1.assign(ridership=h1["ridership"] / 22))
    with pytest.raises(SystemExit, match="stations"):
        h2s.check_scale(committed, h1[h1["station_id"] != h1["station_id"].iloc[0]])


def test_worst_stations_break_ties_by_id():
    stations = {"BB": {"sarima_wape_pct": 5.0}, "AA": {"sarima_wape_pct": 5.0}, "CC": {"sarima_wape_pct": 9.0}}
    assert [w["station_id"] for w in h2s.worst_stations(stations, 3)] == ["CC", "AA", "BB"]
