#!/usr/bin/env python3
"""Score the other models on Jan-Jun 2026, the same months as the frozen SARIMA forecast.

AFTER THE FACT. These forecasts were made on Dec 9-10, 2026, after the 2026 workbooks entered
the project. They use data through Dec 2025 only and have no settings chosen on 2026. Only
SARIMA was frozen in advance (scripts/freeze_forecast.py, scored by scripts/score_frozen_2026.py).

Why: the report calls SARIMA vs the pooled regression a tie at station level, so a reviewer
asked for the same 2026 scoring for every method that has no free settings left.

Each method is forecast from the Dec 2025 origin (fit through 2025-12-31, horizons 1-6 =
Jan-Jun 2026) by the same function its own script uses on the three earlier windows. No model
code is written here:

    Pooled          scripts/pooled_baseline.py forecast_window, ridge lambda 1 (the value chosen
                    on 2024-H2, read from docs/pooled_baseline.json)
    ETS             scripts/ets_baseline.py forecast_window, configuration "trend=add,
                    seasonal=add" (chosen on 2024-H2, read from docs/ets_baseline.json)
    SeasonalNaive   benchmarks.seasonal_naive_forecast (each 2026 month = the same month of 2025)
    Prophet         prophet_baseline.run_prophet_all_stations, settings from configs/model.yaml
    Ensemble        (frozen SARIMA P50 + Pooled) / 2, scripts/ensemble_check.py average_forecasts
    SARIMA          the FROZEN file forecasts/frozen/bart_2026H1_sarima.json (sha256 checked);
                    it is not refit here

No 2026 number can reach a fit: the models are given the committed store (which ends at Dec
2025) plus blank 2026 rows that carry only a station and a month, with ridership empty. They
need those rows only to know which months to forecast. The real 2026 ridership is read
separately, exactly as scripts/score_frozen_2026.py reads it (its functions are reused,
including the check against BART's own Grand Total row), and only used for scoring.

Checks before anything is written (the run stops if one fails):
  * the frozen SARIMA file matches its pinned sha256, and the committed store matches the hash
    recorded in docs/frozen_2026_score.json;
  * seasonal naive from benchmarks.seasonal_naive_forecast equals score_frozen_2026's own
    seasonal naive row by row, and its WAPE equals docs/frozen_2026_score.json (12.56% overall,
    and every month);
  * SARIMA's WAPE equals docs/frozen_2026_score.json (4.21% overall, and every month), and it
    beats seasonal naive at the same number of stations (48).

For every method: WAPE overall and by month, and an exact two-sided Wilcoxon signed-rank test
of SARIMA against it with one pair per station (the station's own six-month WAPE), done exactly
as scripts/significance.py does it (its functions are reused).

Run from the repository root, with the six workbooks in data/raw/bart/ (about 30 seconds):
    uv run python scripts/score_2026_alternatives.py
Writes docs/alternatives_2026_score.json. Without the workbooks it reads data/actuals_2026.csv,
as score_frozen_2026.py does, and writes the same file.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from models.baselines import benchmarks  # noqa: E402
from models.baselines.backtest_windows import window_frames  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sf = _load("score_frozen_2026")       # actuals, hash check, the frozen file
pooled = _load("pooled_baseline")      # pooled regression
ets = _load("ets_baseline")            # ETS
sig = _load("significance")            # wape, station_wape, paired_wilcoxon, CAVEATS
ens = _load("ensemble_check")          # average_forecasts

OUT = REPO / "docs" / "alternatives_2026_score.json"
FROZEN_SCORE = REPO / "docs" / "frozen_2026_score.json"
POOLED_JSON = REPO / "docs" / "pooled_baseline.json"
ETS_JSON = REPO / "docs" / "ets_baseline.json"
COMMAND = "uv run python scripts/score_2026_alternatives.py"

# The Dec 2025 origin: fit through 2025-12-31, forecast the six months after it.
WINDOW = {"id": "2026-H1", "fit_through": "2025-12-31", "first_month": "2026-01", "last_month": "2026-06"}
MONTHS = sf.MONTHS
LABEL = ("after the fact: these forecasts were made on Dec 9-10 after the 2026 workbooks entered the "
         "project, but use data through Dec 2025 only and have no settings chosen on 2026; only SARIMA "
         "was frozen in advance.")
# Methods compared with SARIMA, in the order they are reported.
METHODS = ["Pooled", "ETS", "Prophet", "SeasonalNaive", "Ensemble"]

log = logging.getLogger("score_2026_alternatives")


# ── What the models see ────────────────────────────────────────────────────────

def blank_2026_rows(actuals: pd.DataFrame) -> pd.DataFrame:
    """One row per 2026 station-month with station_id, period and timestamp only: ridership is
    empty. The models need these rows to know which months to forecast, nothing more."""
    return pd.DataFrame({"station_id": actuals["station_id"].astype(str).to_numpy(),
                         "period": actuals["period"].to_numpy(),
                         "timestamp": actuals["timestamp"].to_numpy(),
                         "ridership": np.nan})


def forecast_input(committed: pd.DataFrame, actuals: pd.DataFrame) -> pd.DataFrame:
    """The committed store (through Dec 2025) plus blank 2026 rows."""
    if committed["timestamp"].max() > pd.Timestamp(WINDOW["fit_through"]):
        raise SystemExit("The committed store has a month after Dec 2025")
    return pd.concat([committed, blank_2026_rows(actuals)], ignore_index=True)


def as_rows(preds: pd.DataFrame, name: str) -> pd.DataFrame:
    """A model's forecasts as station_id (str), month ('YYYY-MM') and a column `name` holding
    max(P50, 0), as backtest_windows.score_model scores every model."""
    return pd.DataFrame({"station_id": preds["station_id"].astype(str).to_numpy(),
                         "month": pd.to_datetime(preds["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                         name: np.maximum(preds["p50"].to_numpy(dtype=float), 0)})


# ── The forecasts ──────────────────────────────────────────────────────────────

def fixed_settings() -> tuple[float, dict]:
    """(ridge lambda, ETS configuration), both as chosen on the 2024-H2 tuning window."""
    lam = json.loads(POOLED_JSON.read_text(encoding="utf-8"))["selection"]["chosen_ridge_lambda"]
    if lam != 1.0:
        raise SystemExit(f"docs/pooled_baseline.json says ridge lambda {lam}, expected 1")
    chosen = json.loads(ETS_JSON.read_text(encoding="utf-8"))["selection"]["chosen"]
    config = next(c for c in ets.CANDIDATES if c["name"] == chosen)
    return lam, config


def forecast_all(df: pd.DataFrame, cfg: dict, lam: float, ets_config: dict) -> tuple[dict, dict]:
    """({method: forecast rows}, ETS fit notes) from the Dec 2025 origin."""
    train, test = window_frames(df, cfg, WINDOW)
    if train["timestamp"].max() != pd.Timestamp("2025-12-01") or test["ridership"].notna().any():
        raise SystemExit("Training rows must end at Dec 2025, and the 2026 rows must be blank")
    out = {}
    out["SeasonalNaive"] = as_rows(benchmarks.seasonal_naive_forecast(train, test, "MS"), "SeasonalNaive")
    p, _ = pooled.forecast_window(df, cfg, WINDOW, lam)
    out["Pooled"] = as_rows(p, "Pooled")
    e, failures, conv = ets.forecast_window(df, cfg, WINDOW, ets_config)
    out["ETS"] = as_rows(e, "ETS")
    from models.baselines.prophet_baseline import run_prophet_all_stations
    with tempfile.TemporaryDirectory() as tmp:
        pr = run_prophet_all_stations(df, cfg, output_dir=Path(tmp), train_cutoff=WINDOW["fit_through"],
                                      horizon_steps=len(MONTHS), freq="MS")
    out["Prophet"] = as_rows(pr, "Prophet")
    notes = {"configuration": ets_config["name"],
             "fallback_stations": failures,   # scored as seasonal naive (ets_baseline's rule)
             "convergence_warning_stations": conv}
    return out, notes


def combine(score: pd.DataFrame, forecasts: dict) -> pd.DataFrame:
    """One row per station-month: actual, frozen SARIMA, every method, and the ensemble.
    `score` is score_frozen_2026.score_table's output."""
    table = score.rename(columns={"p50": "SARIMA", "seasonal_naive": "seasonal_naive_lookup"})
    table = table[["station_id", "month", "actual", "SARIMA", "seasonal_naive_lookup"]]
    for name, rows in forecasts.items():
        table = table.merge(rows, on=["station_id", "month"], how="left", validate="one_to_one")
    if table.isna().any().any() or len(table) != 50 * len(MONTHS):
        raise SystemExit("Some station-month has no forecast")
    both = ens.average_forecasts(
        table.assign(window=WINDOW["id"], station=table["station_id"], forecast=table["SARIMA"]),
        table.assign(window=WINDOW["id"], station=table["station_id"], forecast=table["Pooled"]))
    return table.merge(both[["station_id", "month", "ensemble"]].rename(columns={"ensemble": "Ensemble"}),
                       on=["station_id", "month"], validate="one_to_one")


# ── Checks against docs/frozen_2026_score.json ─────────────────────────────────

def check_anchors(table: pd.DataFrame, frozen_score: dict) -> None:
    """Seasonal naive and SARIMA must reproduce frozen_2026_score.json. Raises SystemExit."""
    if not np.array_equal(table["SeasonalNaive"].to_numpy(), table["seasonal_naive_lookup"].to_numpy()):
        raise SystemExit("seasonal_naive_forecast disagrees with score_frozen_2026's same-month-of-2025 lookup")
    want = {"all": frozen_score["overall"], **frozen_score["by_month"]}
    for key, expected in want.items():
        g = table if key == "all" else table[table["month"] == key]
        got = (round(sig.wape(g["actual"], g["SeasonalNaive"]), 2), round(sig.wape(g["actual"], g["SARIMA"]), 2))
        if got != (expected["seasonal_naive_wape_pct"], expected["sarima_wape_pct"]):
            raise SystemExit(f"{key}: seasonal naive / SARIMA WAPE {got}, frozen_2026_score.json has "
                             f"{(expected['seasonal_naive_wape_pct'], expected['sarima_wape_pct'])}")
    wins = sarima_vs(table, "SeasonalNaive")["sarima_better"]
    if wins != frozen_score["stations_where_sarima_beats_seasonal_naive"]:
        raise SystemExit(f"SARIMA beats seasonal naive at {wins} stations, frozen_2026_score.json says "
                         f"{frozen_score['stations_where_sarima_beats_seasonal_naive']}")


# ── Scoring ────────────────────────────────────────────────────────────────────

def sarima_vs(table: pd.DataFrame, method: str) -> dict:
    """Station-level two-sided exact Wilcoxon, SARIMA minus `method` (as significance.py)."""
    diff = sig.station_wape(table, "SARIMA") - sig.station_wape(table, method)
    return sig.paired_wilcoxon(diff.to_numpy(), method="exact")


def method_result(table: pd.DataFrame, method: str) -> dict:
    by_month = {m: round(sig.wape(g["actual"], g[method]), 2) for m, g in table.groupby("month")}
    result = {"wape_pct": round(sig.wape(table["actual"], table[method]), 2),
              "bias_pct": round(float((table[method].sum() - table["actual"].sum()) / table["actual"].sum() * 100), 2),
              "wape_pct_by_month": by_month}
    if method != "SARIMA":
        test = sarima_vs(table, method)
        result["stations_sarima_beats"] = test["sarima_better"]
        result["stations_beating_sarima"] = test["comparator_better"]
        result["wilcoxon_sarima_vs_this"] = test
    return result


def build_report(table: pd.DataFrame, ets_notes: dict, lam: float, frozen_sha: str) -> dict:
    return {
        "label": LABEL,
        "generated_by": "scripts/score_2026_alternatives.py",
        "command": COMMAND,
        "window": {**WINDOW, "n_rows": int(len(table)), "stations": int(table["station_id"].nunique()),
                   "data_used": "the committed feature store, 2022-01 (data.train_start) through 2025-12"},
        "methods": {
            "SARIMA": f"the frozen forecast forecasts/frozen/bart_2026H1_sarima.json, sha256 {frozen_sha} (not refit)",
            "Pooled": f"scripts/pooled_baseline.py forecast_window, ridge lambda {lam:g} (chosen on 2024-H2)",
            "ETS": f"scripts/ets_baseline.py forecast_window, {ets_notes['configuration']} (chosen on 2024-H2)",
            "Prophet": "models/baselines/prophet_baseline.py run_prophet_all_stations, configs/model.yaml settings",
            "SeasonalNaive": "models/baselines/benchmarks.py seasonal_naive_forecast: the same month of 2025",
            "Ensemble": "(frozen SARIMA P50 + Pooled) / 2, scripts/ensemble_check.py average_forecasts",
        },
        "definitions": {
            "wape_pct": "sum |max(P50, 0) - actual| / sum actual * 100 over the 300 station-months",
            "bias_pct": "sum(P50 - actual) / sum(actual) * 100; positive means over-forecast",
            "stations_sarima_beats": "stations (of 50) where SARIMA's own six-month WAPE is lower than this method's",
            "wilcoxon_sarima_vs_this": ("two-sided Wilcoxon signed-rank, exact null, one pair per station: "
                                        "SARIMA's six-month WAPE minus this method's (scripts/significance.py "
                                        "paired_wilcoxon); negative differences mean SARIMA is better"),
        },
        "actuals": ("BART's six 2026 workbooks, read by scripts/score_frozen_2026.py load_2026_actuals and "
                    "checked against BART's Grand Total row"),
        "checks": [
            "frozen SARIMA file matches its pinned sha256",
            "committed feature store matches committed_store_sha256 in docs/frozen_2026_score.json",
            "the models were given blank 2026 rows (ridership empty) and training rows ending Dec 2025",
            "seasonal naive equals score_frozen_2026's same-month-of-2025 lookup row by row",
            "seasonal naive and SARIMA WAPE equal docs/frozen_2026_score.json overall and in every month",
            "SARIMA beats seasonal naive at the station count in docs/frozen_2026_score.json",
        ],
        "results": {m: method_result(table, m) for m in ["SARIMA", *METHODS]},
        "ets_fit": ets_notes,
        "caveats": [
            LABEL,
            "One six-month window. Its p-values say nothing about other windows.",
            sig.CAVEATS[0],  # stations share system-wide shocks, so the p-values overstate the evidence
            ("Five tests (SARIMA against each of five methods) with no multiple-comparison correction; "
             "a Bonferroni reading would require p < 0.05 / 5 = 0.01."),
            ("The SARIMA forecast is the one the deployed API serves; the other methods were run with "
             "their backtest scripts' code, which is the same code as on the 2024-25 windows."),
        ],
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--workbooks", type=Path, default=sf.WORKBOOKS)
    parser.add_argument("--actuals-csv", type=Path, default=sf.ACTUALS_CSV,
                        help="read when the workbooks are absent (default data/actuals_2026.csv)")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    frozen_sha = sf.check_frozen_hash()
    frozen_score = json.loads(FROZEN_SCORE.read_text(encoding="utf-8"))
    if sf.sha256(sf.COMMITTED_STORE) != frozen_score["committed_store_sha256"]:
        raise SystemExit("The committed store is not the one docs/frozen_2026_score.json was scored with")
    payload = json.loads(sf.ff.OUT_JSON.read_text())

    # Actuals, exactly as score_frozen_2026.py reads and checks them (the workbooks, or
    # data/actuals_2026.csv when they are absent).
    actuals, _, _ = sf.load_actuals(args.workbooks, args.actuals_csv)
    sf.check_stations(actuals, list(payload["forecasts"]))

    committed = pd.read_parquet(sf.COMMITTED_STORE)
    committed["timestamp"] = pd.to_datetime(committed["timestamp"])
    cfg = benchmarks.load_config()
    lam, ets_config = fixed_settings()
    forecasts, ets_notes = forecast_all(forecast_input(committed, actuals), cfg, lam, ets_config)

    history = committed[committed["period"] <= pd.Timestamp("2025-12-01")]
    table = combine(sf.score_table(payload, actuals, history), forecasts)
    check_anchors(table, frozen_score)

    report = build_report(table, ets_notes, lam, frozen_sha)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(LABEL)
    for m, r in report["results"].items():
        extra = "" if m == "SARIMA" else (f"; SARIMA better at {r['stations_sarima_beats']}/50 stations, "
                                          f"p = {r['wilcoxon_sarima_vs_this']['p_value']:.3g}")
        print(f"{m:14s} WAPE {r['wape_pct']:5.2f}%{extra}")
    print(f"Wrote {args.out.relative_to(REPO) if args.out.is_relative_to(REPO) else args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
