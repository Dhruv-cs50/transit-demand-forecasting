#!/usr/bin/env python3
"""Score the frozen Jan-Jun 2026 SARIMA forecast against BART's real 2026 ridership.

The forecast in forecasts/frozen/bart_2026H1_sarima.json was made from data through
Dec 2025 and frozen (with a sha256) before the 2026 workbooks entered the project
(BART had already published them; the forecast used none of them). This script
is its out-of-sample test:

  1. Check the frozen file's sha256 against the value pinned below. Stop if it differs.
  2. Read BART's six 2026 workbooks with the pipeline's own code
     (bart_od_from_xlsx.build, then merge_pipeline.load_transit): `ridership` is the
     "Total Trips" sheet summed over destinations for each entry station.
  3. Check those numbers against BART's own "Grand Total" row in each workbook, and
     check the 50 stations are exactly the frozen file's 50.
  4. Write a store with the 2026 rows appended to data/processed/feature_store_2026.parquet
     (gitignored). The committed feature_store.parquet is never touched.
  5. Score: WAPE of P50 and P10-P90 coverage, overall, per month and per station, plus
     seasonal naive (each 2026 month = the same month of 2025) as a baseline.

Run from the repository root, with the six workbooks in data/raw/bart/:
    uv run python scripts/score_frozen_2026.py
Writes docs/frozen_2026_score.json. The same overall numbers come from
    uv run python scripts/freeze_forecast.py --score data/processed/feature_store_2026.parquet

Without the workbooks (git ignores them, so the submission ZIP has none), step 2 reads
data/actuals_2026.csv instead: the same station-month numbers, written from the workbooks by
    uv run python scripts/score_frozen_2026.py --write-actuals-csv
with each row's workbook name and sha256. The Grand Total check of step 3 ran when the CSV was
written. When both are present, the workbooks are used and the CSV must agree with them exactly.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

_spec = importlib.util.spec_from_file_location("freeze_forecast", REPO / "scripts" / "freeze_forecast.py")
ff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ff)

# The hash committed when the forecast was frozen (2026-12-09). Pinned here as well as in
# the .sha256 file, so a regenerated forecast with a regenerated .sha256 cannot pass.
FROZEN_SHA256 = "06b6c83365310999a2aedd4a19094d9b5b09695c32b6347e5afb70c53a759c0e"

WORKBOOKS = REPO / "data" / "raw" / "bart"
COMMITTED_STORE = REPO / "data" / "processed" / "feature_store.parquet"
STORE_2026 = REPO / "data" / "processed" / "feature_store_2026.parquet"
OUT = REPO / "docs" / "frozen_2026_score.json"
MONTHS = ff.EXPECTED_MONTHS  # 2026-01 ... 2026-06
# data/actuals_2026.csv: every 2026 month BART had published on 2026-12-09 (Jan to Nov).
ACTUALS_CSV = REPO / "data" / "actuals_2026.csv"
CSV_MONTHS = [f"2026-{m:02d}" for m in range(1, 12)]
CSV_COLUMNS = ["month", "station_id", "station_name", "ridership", "workbook", "workbook_sha256"]

# For context: the published Jul-Dec 2025 test score (README.md, results table).
TEST_2025H2 = {"window": "2025-07 to 2025-12", "sarima_wape_pct": 3.21,
               "sarima_coverage_pct": 96.7, "seasonal_naive_wape_pct": 10.75}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_frozen_hash() -> str:
    """The frozen file must match its .sha256 file and the hash pinned above."""
    digest = ff.verify()  # raises SystemExit if the file and its .sha256 disagree
    if digest != FROZEN_SHA256:
        raise SystemExit(f"Frozen forecast hashes to {digest}, expected {FROZEN_SHA256}. Not scoring.")
    return digest


def workbook_name(month: str) -> str:
    return f"Ridership_{month.replace('-', '')}.xlsx"


def workbook_paths(workbook_dir: Path, months: list[str] = MONTHS) -> list[Path]:
    paths = [workbook_dir / workbook_name(m) for m in months]
    missing = [p.name for p in paths if not p.exists()]
    if missing:
        raise SystemExit(f"Missing workbooks in {workbook_dir}: {missing}")
    return paths


def load_2026_actuals(workbook_dir: Path, months: list[str] = MONTHS) -> pd.DataFrame:
    """2026 station-month rows (Jan-Jun by default), built by the same code that built the
    committed store."""
    import machine_learning_files.bart_od_from_xlsx as bart_xlsx
    import machine_learning_files.merge_pipeline as merge

    with tempfile.TemporaryDirectory() as tmp_in, tempfile.TemporaryDirectory() as tmp_out:
        for path in workbook_paths(workbook_dir, months):  # only these 2026 workbooks
            (Path(tmp_in) / path.name).write_bytes(path.read_bytes())
        bart_xlsx.build([], tmp_in, Path(tmp_out) / "transit" / "bart")
        merge.RAW_DIR = Path(tmp_out)  # load_transit reads <RAW_DIR>/transit/bart
        rows = merge.load_transit("MS")
    rows = rows.sort_values(["period", "station_id"]).reset_index(drop=True)
    got = sorted(rows["period"].dt.strftime("%Y-%m").unique())
    if got != months:
        raise SystemExit(f"Workbooks gave months {got}, expected {months}")
    return rows


# ── data/actuals_2026.csv: the same rows without the workbooks ─────────────────

def write_actuals_csv(workbook_dir: Path, path: Path = ACTUALS_CSV) -> pd.DataFrame:
    """Read every 2026 workbook (CSV_MONTHS) as load_2026_actuals does, check it against BART's
    Grand Total row, and write one CSV row per station-month with its workbook's sha256."""
    rows = load_2026_actuals(workbook_dir, CSV_MONTHS)
    check_against_bart_totals(rows, bart_grand_totals(workbook_dir, CSV_MONTHS))
    month = rows["period"].dt.strftime("%Y-%m")
    shas = {m: sha256(p) for m, p in zip(CSV_MONTHS, workbook_paths(workbook_dir, CSV_MONTHS))}
    out = pd.DataFrame({"month": month, "station_id": rows["station_id"],
                        "station_name": rows["station_name"],
                        "ridership": rows["ridership"].round().astype("int64"),
                        "workbook": month.map(workbook_name), "workbook_sha256": month.map(shas)})
    # Whole trips: the integer column must give back exactly the floats it came from.
    if not (out["ridership"].astype(float) == rows["ridership"]).all():
        raise SystemExit("A ridership value is not a whole number of trips")
    out.to_csv(path, index=False, lineterminator="\n")
    return out


def actuals_from_csv(path: Path = ACTUALS_CSV, months: list[str] = MONTHS) -> pd.DataFrame:
    """The frame load_2026_actuals(months) returns (same columns, types and order), from the CSV."""
    csv = pd.read_csv(path, dtype={"month": str, "station_id": str, "station_name": str,
                                   "workbook": str, "workbook_sha256": str})
    if list(csv.columns) != CSV_COLUMNS:
        raise SystemExit(f"{path.name}: columns {list(csv.columns)}, expected {CSV_COLUMNS}")
    csv = csv[csv["month"].isin(months)]
    got = sorted(csv["month"].unique())
    if got != months:
        raise SystemExit(f"{path.name} gave months {got}, expected {months}")
    rows = pd.DataFrame({"period": pd.to_datetime(csv["month"] + "-01"),
                         "station_id": csv["station_id"], "station_name": csv["station_name"],
                         "ridership": csv["ridership"].astype("float64")})
    # The columns merge_pipeline.load_transit adds, computed the same way.
    rows["timestamp"] = pd.to_datetime(rows["period"])
    rows["ridership_daily_est"] = rows["ridership"] / 22
    rows["agency_id"] = "BA"
    rows["transit_mode"] = "rail"
    return rows.sort_values(["period", "station_id"]).reset_index(drop=True)


def csv_workbook_shas(path: Path = ACTUALS_CSV, months: list[str] = MONTHS) -> dict[str, str]:
    """{workbook file name: sha256} for `months`, as recorded in the CSV (one value per month)."""
    csv = pd.read_csv(path, dtype=str)
    csv = csv[csv["month"].isin(months)]
    pairs = csv[["workbook", "workbook_sha256"]].drop_duplicates()
    if len(pairs) != len(months) or pairs["workbook"].duplicated().any():
        raise SystemExit(f"{path.name}: expected one workbook sha256 per month")
    return dict(zip(pairs["workbook"], pairs["workbook_sha256"]))


def load_actuals(workbook_dir: Path, csv_path: Path = ACTUALS_CSV) -> tuple[pd.DataFrame, dict, dict]:
    """(Jan-Jun actuals, {workbook: sha256}, BART system total by month).

    The workbooks if all six are in workbook_dir: read, checked against BART's Grand Total row,
    and, if the CSV exists, checked to agree with it exactly. Otherwise the CSV."""
    if all(p.exists() for p in (workbook_dir / workbook_name(m) for m in MONTHS)):
        actuals = load_2026_actuals(workbook_dir)
        system_totals = check_against_bart_totals(actuals, bart_grand_totals(workbook_dir))
        shas = {p.name: sha256(p) for p in workbook_paths(workbook_dir)}
        if csv_path.exists():
            try:
                pd.testing.assert_frame_equal(actuals_from_csv(csv_path), actuals, check_exact=True)
            except AssertionError as e:
                raise SystemExit(f"{csv_path.name} disagrees with the workbooks: {e}") from None
            if csv_workbook_shas(csv_path) != shas:
                raise SystemExit(f"{csv_path.name} records other workbook sha256s than the files in {workbook_dir}")
            print(f"Workbooks read from {workbook_dir}; {csv_path.name} agrees with them")
        return actuals, shas, system_totals
    if not csv_path.exists():
        raise SystemExit(f"Neither the six 2026 workbooks in {workbook_dir} nor {csv_path} exists")
    actuals = actuals_from_csv(csv_path)
    system_totals = {m: float(g["ridership"].sum())
                     for m, g in actuals.groupby(actuals["period"].dt.strftime("%Y-%m"))}
    print(f"No workbooks in {workbook_dir}: read {csv_path.name} "
          "(written from them; checked against BART's Grand Total row then)")
    return actuals, csv_workbook_shas(csv_path), system_totals


def check_stations(actuals: pd.DataFrame, frozen_stations: list[str]) -> None:
    """Every month must have exactly the frozen file's 50 stations."""
    for month, group in actuals.groupby(actuals["period"].dt.strftime("%Y-%m")):
        if sorted(group["station_id"]) != sorted(frozen_stations):
            extra = sorted(set(group["station_id"]) - set(frozen_stations))
            missing = sorted(set(frozen_stations) - set(group["station_id"]))
            raise SystemExit(f"{month}: stations differ from the frozen file; new {extra}, missing {missing}")


def bart_grand_totals(workbook_dir: Path, months: list[str] = MONTHS) -> dict[str, dict[str, float]]:
    """BART's own 'Grand Total' row of the Total Trips sheet: entries per station, per month."""
    import machine_learning_files.bart_od_from_xlsx as bart_xlsx

    totals = {}
    for month, path in zip(months, workbook_paths(workbook_dir, months)):
        raw = pd.read_excel(path, sheet_name="Total Trips", header=None)
        header = raw.iloc[bart_xlsx._find_header_row(raw)]
        grand = raw[raw[0].astype(str).str.strip().str.lower() == "grand total"].iloc[0]
        totals[month] = {bart_xlsx._clean_code(header[c]): float(grand[c])
                         for c in range(1, raw.shape[1])
                         if bart_xlsx._is_station_code(bart_xlsx._clean_code(header[c]))}
    return totals


def check_against_bart_totals(actuals: pd.DataFrame, totals: dict) -> dict[str, float]:
    """Our per-station sums must equal BART's Grand Total row exactly. Returns system totals."""
    system = {}
    for month, group in actuals.groupby(actuals["period"].dt.strftime("%Y-%m")):
        ours = group.set_index("station_id")["ridership"].to_dict()
        if ours != totals[month]:
            raise SystemExit(f"{month}: station sums differ from BART's Grand Total row")
        system[month] = sum(ours.values())
    return system


def build_store_2026(committed: pd.DataFrame, actuals: pd.DataFrame) -> pd.DataFrame:
    """The committed store with the 2026 rows appended. 2026 rows carry ridership only:
    their weather and event columns are empty."""
    if committed["period"].max() >= actuals["period"].min():
        raise SystemExit("The committed store already has 2026 months")
    return pd.concat([committed, actuals], ignore_index=True)


def wape(actual: pd.Series, forecast: pd.Series) -> float:
    """Weighted absolute percentage error, in percent: sum|forecast - actual| / sum(actual)."""
    return float((forecast - actual).abs().sum() / actual.sum() * 100)


def score_table(payload: dict, actuals: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    """One row per station-month: actual, the frozen P10/P50/P90, and seasonal naive
    (the same station's value 12 months earlier, from history up to Dec 2025)."""
    actual = actuals.set_index(["station_id", actuals["period"].dt.strftime("%Y-%m")])["ridership"]
    last_year = history.set_index(["station_id", history["period"].dt.strftime("%Y-%m")])["ridership"]
    rows = []
    for station, months in sorted(payload["forecasts"].items()):
        for month, q in sorted(months.items()):
            year_before = f"{int(month[:4]) - 1}{month[4:]}"
            rows.append({"station_id": station, "month": month,
                         "actual": float(actual[(station, month)]),
                         "p10": q["p10"], "p50": q["p50"], "p90": q["p90"],
                         "seasonal_naive": float(last_year[(station, year_before)])})
    table = pd.DataFrame(rows)
    table["covered"] = (table["p10"] <= table["actual"]) & (table["actual"] <= table["p90"])
    return table


def summarize(t: pd.DataFrame) -> dict:
    """WAPE, bias and coverage of one group of station-months."""
    return {
        "n": len(t),
        "sarima_wape_pct": round(wape(t["actual"], t["p50"]), 2),
        "sarima_bias_pct": round(float((t["p50"].sum() - t["actual"].sum()) / t["actual"].sum() * 100), 2),
        "coverage_p10_p90_pct": round(float(t["covered"].mean() * 100), 1),
        "seasonal_naive_wape_pct": round(wape(t["actual"], t["seasonal_naive"]), 2),
        "actual_total": round(float(t["actual"].sum())),
    }


def build_report(table: pd.DataFrame, frozen_meta: dict, frozen_sha: str,
                 workbook_shas: dict, system_totals: dict) -> dict:
    from machine_learning_files.bart_stations import CODE_TO_NAME

    per_station = {s: {"station_name": CODE_TO_NAME.get(s, s), **summarize(g)}
                   for s, g in table.groupby("station_id")}
    worst = sorted(per_station, key=lambda s: per_station[s]["sarima_wape_pct"], reverse=True)[:5]
    beats_naive = sum(v["sarima_wape_pct"] < v["seasonal_naive_wape_pct"] for v in per_station.values())
    return {
        "description": ("The frozen Jan-Jun 2026 SARIMA forecast (made from data through Dec 2025) "
                        "scored against BART's published 2026 ridership. P50 for WAPE, P10-P90 band "
                        "for coverage; the band is not calibrated. Seasonal naive = same month of 2025."),
        "frozen_forecast": {"path": str(ff.OUT_JSON.relative_to(REPO)), "sha256": frozen_sha,
                            "sha256_check": "matches the .sha256 file and the pinned value",
                            "created_at": frozen_meta["created_at"],
                            "data_last_month": frozen_meta["data_last_month"]},
        "committed_store_sha256": sha256(COMMITTED_STORE),
        "workbooks_sha256": workbook_shas,
        "bart_system_total_check": {"result": "every station sum equals BART's Grand Total row",
                                    "system_total_by_month": system_totals},
        "overall": summarize(table),
        "by_month": {m: summarize(g) for m, g in table.groupby("month")},
        "worst_5_stations": [{"station_id": s, **per_station[s]} for s in worst],
        "stations_where_sarima_beats_seasonal_naive": beats_naive,
        "by_station": per_station,
        "reference_test_2025H2": TEST_2025H2,
        "command": "uv run python scripts/score_frozen_2026.py",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--workbooks", type=Path, default=WORKBOOKS,
                        help="folder holding Ridership_202601.xlsx ... Ridership_202606.xlsx")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--actuals-csv", type=Path, default=ACTUALS_CSV,
                        help="read when the workbooks are absent (default data/actuals_2026.csv)")
    parser.add_argument("--write-actuals-csv", action="store_true",
                        help="write --actuals-csv from the Jan-Nov 2026 workbooks, then stop")
    args = parser.parse_args()

    if args.write_actuals_csv:
        rows = write_actuals_csv(args.workbooks, args.actuals_csv)
        print(f"Wrote {len(rows)} rows ({rows['month'].min()} to {rows['month'].max()}, "
              f"{rows['station_id'].nunique()} stations) to {args.actuals_csv}")
        return

    frozen_sha = check_frozen_hash()
    payload = json.loads(ff.OUT_JSON.read_text())

    actuals, workbook_shas, system_totals = load_actuals(args.workbooks, args.actuals_csv)
    check_stations(actuals, list(payload["forecasts"]))

    committed = pd.read_parquet(COMMITTED_STORE)
    store_2026 = build_store_2026(committed, actuals)
    store_2026.to_parquet(STORE_2026, index=False)

    history = committed[committed["period"] <= pd.Timestamp("2025-12-01")]
    table = score_table(payload, actuals, history)
    report = build_report(table, payload["metadata"], frozen_sha, workbook_shas, system_totals)

    # Same answer as freeze_forecast.py --score, which uses the same definitions.
    check = ff.score(payload, store_2026)
    assert (check["n"], check["wape_pct"], check["coverage_pct"]) == (
        report["overall"]["n"], report["overall"]["sarima_wape_pct"], report["overall"]["coverage_p10_p90_pct"])

    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    o = report["overall"]
    print(f"sha256 OK: {frozen_sha}")
    print(f"Jan-Jun 2026, {o['n']} station-months: SARIMA WAPE {o['sarima_wape_pct']}%, "
          f"coverage {o['coverage_p10_p90_pct']}%, seasonal naive WAPE {o['seasonal_naive_wape_pct']}%")
    print(f"Wrote {args.out.relative_to(REPO) if args.out.is_relative_to(REPO) else args.out}")


if __name__ == "__main__":
    main()
