#!/usr/bin/env python3
"""Calibrate SARIMA's P10-P90 band with one width factor k, validated once on Jan-Jun 2026.

The plan, committed before anything here was computed: docs/sarima-calibration-2026.md.

In two sentences
    k stretches or shrinks SARIMA's own band around its P50 (lower' = P50 - k (P50 - P10),
    upper' = P50 + k (P90 - P50)) and is the smallest k on 0.30, 0.31, ..., 2.00 whose band holds
    at least 80% of the actuals in the three backtest windows pooled (2024-H2, 2025-H1, 2025-H2;
    900 station-months). The same k is applied once to the frozen Jan-Jun 2026 forecast, and the
    result passes if that band holds 75-85% of BART's real 2026 ridership.

Inputs
    docs/window_forecasts.csv                  SARIMA's backtest forecasts (as scripts/band_scaling.py)
    forecasts/frozen/bart_2026H1_sarima.json   the frozen 2026 forecast (sha256 checked)
    data/raw/bart/Ridership_2026{01..06}.xlsx  BART's 2026 workbooks (gitignored), read and checked
                                               exactly as scripts/score_frozen_2026.py does; without
    data/actuals_2026.csv                      them, the same Jan-Jun rows from this committed CSV
Checks before anything is written
    - raw (k = 1) backtest coverage equals website/data/backtest_windows.json (80.33/91.00/96.67);
    - raw 2026 coverage equals docs/frozen_2026_score.json, overall and per month;
    - the backtest and 2026 station sets are the same 50 stations.

The scaling, the choice of k and the station-cluster bootstrap are band_scaling.py's own functions
(same grid, 2,000 resamples, seed 163, one shared table of draws), so the two scripts cannot drift.

Run from the repository root:
    uv run python scripts/calibrate_sarima_2026.py
Writes docs/sarima_calibration_2026.json. Nothing in it carries a timestamp, so reruns write the
same bytes. The 2026 actuals come from score_frozen_2026.load_actuals: the six workbooks in
data/raw/bart/ if they are there (and data/actuals_2026.csv must then agree with them exactly),
otherwise data/actuals_2026.csv, which ships in the submission ZIP. Both give the same bytes.

Applying k to the website (only if the validation passed)
    uv run python scripts/calibrate_sarima_2026.py --apply-website
rewrites website/data/forecasts_sarima.json (p10/p90 from p10_raw/p90_raw, scaled by k) and
SARIMA's row of website/data/model_comparison.json with evaluation/sarima_width_factor.py, the
same functions scripts/export_website_data.py applies on a full export. It needs no workbooks and
gives the same bytes when run twice. Every other website file is left alone.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bs = _load_script("band_scaling")          # scale_band, choose_k, bootstrap helpers

from evaluation import sarima_width_factor  # noqa: E402

PLAN = "docs/sarima-calibration-2026.md"
WINDOW_FORECASTS = ROOT / "docs" / "window_forecasts.csv"
BACKTEST_JSON = ROOT / "website" / "data" / "backtest_windows.json"
FROZEN_SCORE = ROOT / "docs" / "frozen_2026_score.json"
# Read when the workbooks are absent (as scripts/score_frozen_2026.py does).
ACTUALS_CSV = ROOT / "data" / "actuals_2026.csv"
OUT = ROOT / "docs" / "sarima_calibration_2026.json"
COMMAND = "uv run python scripts/calibrate_sarima_2026.py"

MODEL = "SARIMA"
FIT_WINDOWS = ["2024-H2", "2025-H1", "2025-H2"]     # all three backtest windows, pooled
VALIDATION = "2026-H1"                              # Jan-Jun 2026, the frozen forecast
TARGET = bs.TARGET                                  # 80
RULE_LOW, RULE_HIGH = bs.RULE_LOW, bs.RULE_HIGH     # 75, 85


# ── Pure parts (tested on hand-built rows) ─────────────────────────────────────

def fit_k(fit_rows: pd.DataFrame) -> float | None:
    """The smallest k on band_scaling's grid whose coverage on fit_rows is at least 80%."""
    return bs.choose_k(fit_rows)["chosen_k"]


def passes(coverage_pct: float) -> bool:
    """The pass rule: the validation coverage point estimate is inside 75-85% (inclusive). Written
    down in the plan (f3a7cbd) before any narrowed result, but after the raw 2026 coverage (94.3%)
    was known (6ab4c01)."""
    return bool(RULE_LOW <= coverage_pct <= RULE_HIGH)


def frozen_rows(table: pd.DataFrame) -> pd.DataFrame:
    """score_frozen_2026.score_table's output -> band_scaling's row layout (station, forecast,
    lower, upper, actual), checking every band contains its own P50."""
    rows = pd.DataFrame({
        "window": VALIDATION, "station": table["station_id"].astype(str), "month": table["month"],
        "model": MODEL, "forecast": table["p50"].astype(float), "actual": table["actual"].astype(float),
        "lower": table["p10"].astype(float), "upper": table["p90"].astype(float),
    }).reset_index(drop=True)
    if rows[["forecast", "actual", "lower", "upper"]].isna().any().any():
        raise ValueError("every 2026 row must have P10, P50, P90 and an actual")
    if ((rows["lower"] > rows["forecast"]) | (rows["forecast"] > rows["upper"])).any():
        raise ValueError("a 2026 row has its P50 outside its own band")
    return rows


def _r(x):
    return None if x is None else round(float(x), 2)


def _entry(rows: pd.DataFrame, k: float, stations: list[str], draws: np.ndarray) -> dict:
    stats = bs.band_stats(rows, k)
    return {
        "coverage_pct": _r(stats["coverage_pct"]),
        "coverage_95ci_pct": bs.coverage_interval(rows, k, stations, draws),
        "within_75_85": passes(stats["coverage_pct"]),
        "mean_width": _r(stats["mean_width"]),
        "mean_width_pct_of_forecast": _r(stats["mean_width_pct_of_forecast"]),
    }


def check_inputs(backtest_rows: pd.DataFrame, rows_2026: pd.DataFrame, backtest: dict,
                 frozen_score: dict) -> list[str]:
    """Stop unless raw coverage reproduces the published numbers and the station sets agree.
    Returns the sorted station list the bootstrap draws from."""
    bs.check_raw_coverage(backtest_rows, backtest)
    stations = bs.station_list(backtest_rows[backtest_rows["model"] == MODEL])
    if sorted(rows_2026["station"].unique()) != stations:
        raise RuntimeError("the 2026 stations differ from the backtest stations")
    if rows_2026.groupby("station").size().nunique() != 1:
        raise RuntimeError("every station must have the same number of 2026 months")
    raw = round(bs.band_stats(rows_2026, 1.0)["coverage_pct"], 1)
    want = frozen_score["overall"]["coverage_p10_p90_pct"]
    if raw != want:
        raise RuntimeError(f"raw 2026 coverage {raw} vs {want} in {FROZEN_SCORE.name}")
    for month, sub in rows_2026.groupby("month"):
        got = round(bs.band_stats(sub, 1.0)["coverage_pct"], 1)
        if got != frozen_score["by_month"][month]["coverage_p10_p90_pct"]:
            raise RuntimeError(f"raw 2026 coverage in {month} differs from {FROZEN_SCORE.name}")
    return stations


def run(backtest_rows: pd.DataFrame, rows_2026: pd.DataFrame, backtest: dict, frozen_score: dict) -> dict:
    stations = check_inputs(backtest_rows, rows_2026, backtest, frozen_score)
    draws = bs.station_draws(len(stations))       # one table of draws for every figure
    sarima = backtest_rows[backtest_rows["model"] == MODEL]
    fit_rows = sarima[sarima["window"].isin(FIT_WINDOWS)]
    pick = bs.choose_k(fit_rows)
    k = pick["chosen_k"]

    result = {
        "generated_by": "scripts/calibrate_sarima_2026.py",
        "command": COMMAND,
        "plan": PLAN,
        "inputs": ["docs/window_forecasts.csv", "forecasts/frozen/bart_2026H1_sarima.json",
                   "data/raw/bart/Ridership_202601.xlsx .. Ridership_202606.xlsx (gitignored)"],
        "checks": ["raw backtest coverage equals website/data/backtest_windows.json coverage_own_band",
                   "raw 2026 coverage equals docs/frozen_2026_score.json, overall and per month",
                   "frozen forecast sha256 and BART Grand Total checks as in scripts/score_frozen_2026.py",
                   "the 50 stations are the same in the backtest and in 2026"],
        "method": {
            "scaling": "lower' = P50 - k (P50 - P10), upper' = P50 + k (P90 - P50); P50 unchanged",
            "k_rule": f"the smallest k on {bs.K_GRID[0]:.2f}, {bs.K_GRID[1]:.2f}, ..., {bs.K_GRID[-1]:.2f} "
                      f"whose coverage on the pooled fitting rows is at least {TARGET:g}%",
            "fit_windows": FIT_WINDOWS,
            "validation": "the frozen Jan-Jun 2026 forecast's own P10/P50/P90, scaled by the same k, "
                          "scored once against BART's 2026 ridership",
            "pass_rule": f"2026 coverage point estimate between {RULE_LOW:g}% and {RULE_HIGH:g}% inclusive; "
                         "the bootstrap interval is reported, not tested",
            "bootstrap": {
                "what": "station-cluster bootstrap as in scripts/band_scaling.py: draw the 50 stations "
                        "with replacement and keep each drawn station's months together (6 per window "
                        "or in 2026, 18 on the pooled fitting rows)",
                "resamples": bs.N_RESAMPLES,
                "seed": bs.SEED,
                "interval": "2.5th to 97.5th percentile of the resampled coverages",
                "limits": "k is held fixed in every resample and a shock that hits all stations in the "
                          "same month is not captured, so the interval is the least uncertainty there is",
            },
        },
        "k": k,
        "fit": {
            "rows": int(len(fit_rows)),
            "coverage_pct": _r(pick["chosen_k_coverage_pct"]),
            "coverage_95ci_pct": bs.coverage_interval(fit_rows, k, stations, draws) if k is not None else None,
            "note": None if k is not None else
                    f"no k on the grid reaches {TARGET:g}% on the fitting rows",
            "by_window": [
                {"window": w, "role": "fitting window (in-sample for k)", "n": int((sarima["window"] == w).sum()),
                 "raw": _entry(sarima[sarima["window"] == w], 1.0, stations, draws),
                 "scaled": (_entry(sarima[sarima["window"] == w], k, stations, draws) if k is not None else None)}
                for w in FIT_WINDOWS
            ],
        },
    }
    if k is None:
        result["validation_2026"] = None
        result["pass"] = False
        return result

    scaled = _entry(rows_2026, k, stations, draws)
    by_month = {}
    for month, sub in rows_2026.groupby("month"):
        by_month[month] = {"n": int(len(sub)),
                           "raw_coverage_pct": _r(bs.band_stats(sub, 1.0)["coverage_pct"]),
                           "scaled_coverage_pct": _r(bs.band_stats(sub, k)["coverage_pct"])}
    result["validation_2026"] = {
        "window": "Jan-Jun 2026 (frozen forecast, data through Dec 2025)",
        "n": int(len(rows_2026)),
        "raw": _entry(rows_2026, 1.0, stations, draws),
        "scaled": scaled,
        "by_month": by_month,
    }
    result["pass"] = scaled["within_75_85"]
    lo, hi = scaled["coverage_95ci_pct"]
    result["reading"] = (
        f"k = {k:.2f}, fitted on {len(fit_rows)} backtest station-months ({scaled_fit_text(result)}). "
        f"On Jan-Jun 2026 the scaled band held {scaled['coverage_pct']:.1f}% of actuals "
        f"(95% station bootstrap {lo:.1f}-{hi:.1f}%), against {result['validation_2026']['raw']['coverage_pct']:.1f}% "
        f"for the raw band: {'PASS' if result['pass'] else 'FAIL'} against the 75-85% target, written down "
        f"before any narrowed result but after the raw 2026 coverage was known."
    )
    return result


def scaled_fit_text(result: dict) -> str:
    parts = [f"{w['window']} {w['scaled']['coverage_pct']:.1f}%" for w in result["fit"]["by_window"]]
    return f"pooled {result['fit']['coverage_pct']:.1f}%; " + ", ".join(parts)


# ── Applying k to the committed website data ───────────────────────────────────

def apply_website(data_dir: Path, result_path: Path = OUT) -> dict:
    """Rewrite forecasts_sarima.json and SARIMA's model_comparison.json row in data_dir with the
    validated k, in the export's own JSON layout. Refuses if the validation did not pass."""
    wf = sarima_width_factor.load(result_path)
    if wf is None:
        raise SystemExit(f"{result_path}: no validated width factor (validation did not pass); nothing applied")
    fc_path, cmp_path = data_dir / "forecasts_sarima.json", data_dir / "model_comparison.json"
    records = sarima_width_factor.scale_records(json.loads(fc_path.read_text()), wf)
    comparison = sarima_width_factor.scale_comparison(json.loads(cmp_path.read_text()), wf)
    with open(fc_path, "w") as f:          # same layout as export_website_data.py
        json.dump(records, f)
    with open(cmp_path, "w") as f:
        json.dump(comparison, f, indent=2)
    return wf


# ── Loading the real inputs ────────────────────────────────────────────────────

def load_2026_rows(workbooks: Path, actuals_csv: Path = ACTUALS_CSV) -> pd.DataFrame:
    """The frozen forecast joined to BART's 2026 actuals, with every check score_frozen_2026.py makes.

    The actuals are read by score_frozen_2026.load_actuals: the workbooks if all six are present
    (checked against BART's Grand Total row and against the CSV), otherwise data/actuals_2026.csv."""
    sf = _load_script("score_frozen_2026")
    sf.check_frozen_hash()
    payload = json.loads(sf.ff.OUT_JSON.read_text())
    actuals, _, _ = sf.load_actuals(workbooks, actuals_csv)
    sf.check_stations(actuals, list(payload["forecasts"]))
    committed = pd.read_parquet(sf.COMMITTED_STORE)
    history = committed[committed["period"] <= pd.Timestamp("2025-12-01")]
    return frozen_rows(sf.score_table(payload, actuals, history))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--workbooks", type=Path, default=ROOT / "data" / "raw" / "bart")
    parser.add_argument("--actuals-csv", type=Path, default=ACTUALS_CSV,
                        help="read when the workbooks are absent (default data/actuals_2026.csv)")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--apply-website", action="store_true",
                        help="apply the validated k to website/data (forecasts_sarima.json, model_comparison.json)")
    parser.add_argument("--website-data", type=Path, default=ROOT / "website" / "data")
    args = parser.parse_args(argv)

    if args.apply_website:
        wf = apply_website(args.website_data, args.out)
        print(f"applied k = {wf['k']:.2f} to {args.website_data}: {wf['label']}")
        return 0

    backtest_rows = bs.load_rows(WINDOW_FORECASTS)
    rows_2026 = load_2026_rows(args.workbooks, args.actuals_csv)
    backtest = json.loads(BACKTEST_JSON.read_text(encoding="utf-8"))
    frozen_score = json.loads(FROZEN_SCORE.read_text(encoding="utf-8"))
    result = run(backtest_rows, rows_2026, backtest, frozen_score)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(result.get("reading", f"no k: {result['fit']['note']}"))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
