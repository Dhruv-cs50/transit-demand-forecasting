#!/usr/bin/env python3
"""95% intervals on the pooled WAPE difference, SARIMA minus each comparator, in every window.

Why. docs/significance.json tests SARIMA against each comparator with a Wilcoxon test on station
WAPEs, which weights every station equally. The headline WAPE weights stations by their trips, so a
big station counts more. This script puts an interval on the headline number itself: the pooled
WAPE of SARIMA minus the pooled WAPE of the comparator (in percentage points; negative = SARIMA
better).

How (a station-cluster bootstrap, the resampler of scripts/band_scaling.py):
    1. draw 50 stations from the 50 with replacement (band_scaling.station_draws: 2,000 resamples,
       seed 163), keeping each station's six months together;
    2. in each resample, recompute both pooled WAPEs on the drawn stations' rows and take the
       difference: sum(|SARIMA error| - |comparator error|) / sum(actual) * 100;
    3. the 2.5th and 97.5th percentiles of the 2,000 differences are the interval
       (band_scaling.interval_95). The point estimate is the difference on all 50 stations.
One table of draws is shared by every window and comparator, so SARIMA and the comparator always
see the same stations (a paired difference).

Comparators: the pooled regression, ETS, Prophet and seasonal naive, on 2024-H2, 2025-H1 and
2025-H2, from docs/window_forecasts.csv and docs/pooled_forecasts.csv. Before anything is computed,
those files are checked against the published WAPEs and station counts with scripts/significance.py's
own checks (check_window_forecasts, check_pooled_forecasts).

Jan-Jun 2026 is not included: docs/alternatives_2026_score.json keeps only aggregate scores for the
other methods, not their per-station-month forecasts, so there is nothing to resample.

Nothing is refit and nothing is random beyond the fixed seed, so reruns write the same bytes.
Run from the repository root (a few seconds):
    uv run python scripts/wape_difference_ci.py
Writes docs/wape_difference_ci.json.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bs = _load("band_scaling")     # station_draws, interval_95, N_RESAMPLES, SEED
sig = _load("significance")    # wape, published-number checks, WINDOW_ROLES

OUT = REPO / "docs" / "wape_difference_ci.json"
WINDOW_FORECASTS = REPO / "docs" / "window_forecasts.csv"
POOLED_FORECASTS = REPO / "docs" / "pooled_forecasts.csv"
POOLED_JSON = REPO / "docs" / "pooled_baseline.json"
BACKTEST_JSON = REPO / "website" / "data" / "backtest_windows.json"
COMMAND = "uv run python scripts/wape_difference_ci.py"
WINDOWS = ["2024-H2", "2025-H1", "2025-H2"]
COMPARATORS = {"pooled": "pooled regression", "ETS": "ETS", "Prophet": "Prophet",
               "SeasonalNaive": "seasonal naive"}


def per_station_sums(rows: pd.DataFrame, stations: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each station (in the order of `stations`): sum |SARIMA error|, sum |comparator error| and
    sum actual. rows: station, actual, sarima, comparator."""
    g = (rows.assign(abs_s=(rows["sarima"] - rows["actual"]).abs(),
                     abs_c=(rows["comparator"] - rows["actual"]).abs())
         .groupby("station")[["abs_s", "abs_c", "actual"]].sum()
         .reindex(stations))
    if g.isna().any().any():
        raise ValueError("every station must have rows")
    return g["abs_s"].to_numpy(), g["abs_c"].to_numpy(), g["actual"].to_numpy()


def wape_difference(abs_s: np.ndarray, abs_c: np.ndarray, actual: np.ndarray, draws: np.ndarray | None = None):
    """Pooled WAPE of SARIMA minus the comparator's, in percentage points. With draws (resamples x
    stations), one difference per resample over the drawn stations; without, over all stations."""
    if draws is None:
        return float((abs_s.sum() - abs_c.sum()) / actual.sum() * 100)
    return (abs_s[draws].sum(axis=1) - abs_c[draws].sum(axis=1)) / actual[draws].sum(axis=1) * 100


def paired_rows(frame: pd.DataFrame, window: str, comparator: str) -> pd.DataFrame:
    """One window's SARIMA and comparator forecasts side by side: station, month, actual, sarima, comparator."""
    key = ["station", "month"]
    g = frame[frame["window"] == window]
    s = g[g["model"] == "SARIMA"][key + ["actual", "forecast"]].rename(columns={"forecast": "sarima"})
    c = g[g["model"] == comparator][key + ["actual", "forecast"]].rename(columns={"forecast": "comparator",
                                                                                   "actual": "actual_c"})
    rows = s.merge(c, on=key, how="inner", validate="one_to_one")
    if len(rows) != len(s) or len(rows) != len(c) or not (rows["actual"] == rows["actual_c"]).all():
        raise ValueError(f"{window}: SARIMA and {comparator} rows or actuals differ")
    return rows.drop(columns="actual_c")


def run(frame: pd.DataFrame) -> dict:
    """Every window x comparator. frame: window_forecasts.csv and pooled_forecasts.csv rows together."""
    stations = sorted(frame["station"].unique())
    draws = bs.station_draws(len(stations))
    results = []
    for window in WINDOWS:
        for comp, name in COMPARATORS.items():
            rows = paired_rows(frame, window, comp)
            if len(rows) != 300 or sorted(rows["station"].unique()) != stations:
                raise ValueError(f"{window} {comp}: expected 300 rows over the 50 stations")
            abs_s, abs_c, actual = per_station_sums(rows, stations)
            point = wape_difference(abs_s, abs_c, actual)
            # The point estimate is exactly the published WAPE difference (to rounding).
            check = sig.wape(rows["actual"], rows["sarima"]) - sig.wape(rows["actual"], rows["comparator"])
            if not np.isclose(point, check):
                raise ValueError(f"{window} {comp}: {point} vs {check}")
            ci = bs.interval_95(wape_difference(abs_s, abs_c, actual, draws))
            results.append({
                "window": window,
                "role": sig.WINDOW_ROLES[window],
                "comparator": name,
                "sarima_wape_pct": round(sig.wape(rows["actual"], rows["sarima"]), 2),
                "comparator_wape_pct": round(sig.wape(rows["actual"], rows["comparator"]), 2),
                "difference_pp": round(point, 2),
                "ci95_pp": ci,
                "interval_excludes_zero": bool(ci[1] < 0 or ci[0] > 0),
            })
    return {
        "generated_by": "scripts/wape_difference_ci.py",
        "command": COMMAND,
        "inputs": ["docs/window_forecasts.csv", "docs/pooled_forecasts.csv"],
        "definitions": {
            "difference_pp": ("pooled WAPE of SARIMA minus pooled WAPE of the comparator over the window's 300 "
                              "station-months, in percentage points; negative = SARIMA better"),
            "ci95_pp": ("95% station-cluster bootstrap interval: 2,000 resamples of the 50 stations with "
                        "replacement (seed 163, scripts/band_scaling.py station_draws), each station's six "
                        "months kept together, the same draws for every window and comparator; 2.5th to 97.5th "
                        "percentile of the resampled differences (band_scaling.interval_95)"),
            "interval_excludes_zero": "true when the whole interval is on one side of zero",
        },
        "bootstrap": {"resamples": bs.N_RESAMPLES, "seed": bs.SEED, "unit": "station (all its months together)"},
        "relation_to_significance_json": (
            "docs/significance.json's Wilcoxon test uses each station's own WAPE, so every station counts the "
            "same. This interval is on the pooled WAPE, where a station counts in proportion to its trips, which "
            "is how the headline WAPE is computed. The two can disagree when SARIMA wins many small stations and "
            "loses a few large ones, or the reverse."),
        "not_included": ("Jan-Jun 2026: docs/alternatives_2026_score.json keeps only aggregate scores for the other "
                         "methods, not their per-station-month forecasts, so there is nothing to resample."),
        "results": results,
        "caveats": [
            ("Stations are resampled, months are not: a shock that hits every station in the same month (a "
             "holiday, a fare change) is shared by all resamples, so the intervals show the least uncertainty "
             "there is, not the most."),
            "2024-H2 is the tuning window (orders, Fourier order, ETS configuration and ridge lambda chosen on it).",
            "Twelve intervals with no multiple-comparison correction.",
        ],
    }


def load_frame() -> pd.DataFrame:
    """docs/window_forecasts.csv plus docs/pooled_forecasts.csv, after significance.py's checks that
    they reproduce the published WAPEs and station counts."""
    window_frame = pd.read_csv(WINDOW_FORECASTS, dtype={"station": str})
    backtest = json.loads(BACKTEST_JSON.read_text(encoding="utf-8"))
    sig.check_window_forecasts(window_frame, {(r["window"], r["model"]): r for r in backtest["rows"]})
    pooled = pd.read_csv(POOLED_FORECASTS, dtype={"station": str})
    sig.check_pooled_forecasts(pooled, window_frame, json.loads(POOLED_JSON.read_text(encoding="utf-8")))
    return pd.concat([window_frame, pooled], ignore_index=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    report = run(load_frame())
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for r in report["results"]:
        lo, hi = r["ci95_pp"]
        print(f"{r['window']} SARIMA - {r['comparator']}: {r['difference_pp']:+.2f} pp [{lo:+.2f}, {hi:+.2f}]")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
