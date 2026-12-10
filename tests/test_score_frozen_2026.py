"""scripts/score_frozen_2026.py: scoring the frozen Jan-Jun 2026 forecast.

The BART workbooks are not in git, so these tests use small made-up numbers and
check the arithmetic by hand."""

import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("score_frozen_2026", REPO / "scripts" / "score_frozen_2026.py")
sf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sf)


def _rows(values: dict) -> pd.DataFrame:
    """{(station, 'YYYY-MM'): ridership} -> frame with station_id, period, timestamp, ridership."""
    df = pd.DataFrame([(s, pd.Timestamp(m + "-01"), v) for (s, m), v in values.items()],
                      columns=["station_id", "period", "ridership"])
    return df.assign(timestamp=df["period"])


PAYLOAD = {"forecasts": {
    "AA": {"2026-01": {"p10": 90.0, "p50": 100.0, "p90": 110.0},
           "2026-02": {"p10": 90.0, "p50": 100.0, "p90": 110.0}},
    "BB": {"2026-01": {"p10": 280.0, "p50": 300.0, "p90": 320.0},
           "2026-02": {"p10": 280.0, "p50": 300.0, "p90": 320.0}},
}}
ACTUALS = _rows({("AA", "2026-01"): 110.0, ("AA", "2026-02"): 80.0,
                 ("BB", "2026-01"): 300.0, ("BB", "2026-02"): 310.0})
HISTORY = _rows({("AA", "2025-01"): 100.0, ("AA", "2025-02"): 100.0,
                 ("BB", "2025-01"): 250.0, ("BB", "2025-02"): 250.0})


@pytest.fixture
def table() -> pd.DataFrame:
    return sf.score_table(PAYLOAD, ACTUALS, HISTORY)


def test_score_table_lines_up_forecast_actual_and_last_year(table):
    row = table.set_index(["station_id", "month"]).loc[("BB", "2026-02")]
    assert (row["actual"], row["p50"], row["seasonal_naive"]) == (310.0, 300.0, 250.0)
    # 110 is the P90 itself, so it counts as inside; 80 is below the P10 of 90.
    assert table["covered"].tolist() == [True, False, True, True]


def test_summary_by_hand(table):
    s = sf.summarize(table)
    # |100-110| + |100-80| + |300-300| + |300-310| = 40 over actual 800
    assert s["sarima_wape_pct"] == 5.0
    # forecast 800 against actual 800
    assert s["sarima_bias_pct"] == 0.0
    assert s["coverage_p10_p90_pct"] == 75.0
    # |100-110| + |100-80| + |250-300| + |250-310| = 140 over 800
    assert s["seasonal_naive_wape_pct"] == 17.5
    assert s["n"] == 4


def test_matches_freeze_forecast_score(table):
    """The same WAPE and coverage as scripts/freeze_forecast.py --score."""
    check = sf.ff.score(PAYLOAD, ACTUALS)
    s = sf.summarize(table)
    assert (check["wape_pct"], check["coverage_pct"]) == (s["sarima_wape_pct"], s["coverage_p10_p90_pct"])


def test_wrong_hash_stops_scoring(monkeypatch):
    monkeypatch.setattr(sf.ff, "verify", lambda: "0" * 64)
    with pytest.raises(SystemExit, match="expected"):
        sf.check_frozen_hash()


def test_committed_frozen_file_passes_the_hash_check():
    assert sf.check_frozen_hash() == sf.FROZEN_SHA256


def test_new_or_missing_station_is_refused():
    with pytest.raises(SystemExit, match="new \\['CC'\\]"):
        sf.check_stations(_rows({("AA", "2026-01"): 1.0, ("CC", "2026-01"): 1.0}), ["AA", "BB"])
    sf.check_stations(ACTUALS, ["BB", "AA"])  # same stations: no error


def test_station_sums_must_equal_bart_grand_total():
    totals = {"2026-01": {"AA": 110.0, "BB": 300.0}, "2026-02": {"AA": 80.0, "BB": 310.0}}
    assert sf.check_against_bart_totals(ACTUALS, totals) == {"2026-01": 410.0, "2026-02": 390.0}
    totals["2026-02"]["BB"] = 311.0
    with pytest.raises(SystemExit, match="2026-02"):
        sf.check_against_bart_totals(ACTUALS, totals)


def test_store_2026_appends_and_refuses_overlap():
    store = sf.build_store_2026(HISTORY, ACTUALS)
    assert len(store) == 8 and store["period"].max() == pd.Timestamp("2026-02-01")
    with pytest.raises(SystemExit):
        sf.build_store_2026(store, ACTUALS)


def test_committed_report_is_for_the_frozen_file():
    report = json.loads(sf.OUT.read_text())
    assert report["frozen_forecast"]["sha256"] == sf.FROZEN_SHA256
    assert report["frozen_forecast"]["data_last_month"] == "2025-12"
    assert report["overall"]["n"] == 300
    assert sorted(report["by_month"]) == sf.MONTHS
    assert len(report["by_station"]) == 50


# ── data/actuals_2026.csv: scoring without the workbooks ───────────────────────

def test_committed_actuals_csv_covers_jan_to_nov_2026():
    csv = pd.read_csv(sf.ACTUALS_CSV, dtype={"station_id": str})
    assert list(csv.columns) == sf.CSV_COLUMNS
    assert sorted(csv["month"].unique()) == sf.CSV_MONTHS
    assert (csv.groupby("month")["station_id"].nunique() == 50).all() and len(csv) == 550
    assert csv["ridership"].dtype == "int64" and (csv["ridership"] > 0).all()


def test_actuals_csv_is_the_scored_data():
    """The CSV's Jan-Jun rows are the workbooks docs/frozen_2026_score.json was scored on:
    same workbook sha256s, same BART system totals."""
    report = json.loads(sf.OUT.read_text())
    assert sf.csv_workbook_shas() == report["workbooks_sha256"]
    actuals = sf.actuals_from_csv()
    totals = actuals.groupby(actuals["period"].dt.strftime("%Y-%m"))["ridership"].sum().to_dict()
    assert totals == report["bart_system_total_check"]["system_total_by_month"]
    assert list(actuals.columns) == ["period", "station_id", "station_name", "ridership", "timestamp",
                                     "ridership_daily_est", "agency_id", "transit_mode"]


def test_scoring_from_the_csv_reproduces_the_committed_report(tmp_path, monkeypatch):
    out = tmp_path / "score.json"
    monkeypatch.setattr("sys.argv", ["score_frozen_2026.py", "--workbooks", str(tmp_path / "none"),
                                     "--out", str(out)])
    monkeypatch.setattr(sf, "STORE_2026", tmp_path / "feature_store_2026.parquet")
    sf.main()
    assert out.read_bytes() == sf.OUT.read_bytes()


def test_csv_that_disagrees_with_the_workbooks_is_refused(tmp_path, monkeypatch):
    for m in sf.MONTHS:
        (tmp_path / sf.workbook_name(m)).write_bytes(b"")  # present; the readers are faked
    wrong = sf.actuals_from_csv()
    wrong.loc[0, "ridership"] += 1
    monkeypatch.setattr(sf, "load_2026_actuals", lambda d, months=sf.MONTHS: wrong)
    monkeypatch.setattr(sf, "check_against_bart_totals", lambda a, t: {})
    monkeypatch.setattr(sf, "bart_grand_totals", lambda d, months=sf.MONTHS: {})
    with pytest.raises(SystemExit, match="disagrees with the workbooks"):
        sf.load_actuals(tmp_path)


def test_no_workbooks_and_no_csv_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="Neither"):
        sf.load_actuals(tmp_path, tmp_path / "missing.csv")
