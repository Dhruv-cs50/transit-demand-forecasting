#!/usr/bin/env python3
"""Band scaling: can one width factor k fix SARIMA's 80% band? (an evaluation only)

What this does
    Every SARIMA (and Prophet) forecast comes with its own band: lower = p10, upper = p90, so the
    band should contain the actual about 80% of the time. This script stretches or shrinks every
    band by one number k, keeping the point forecast f in the middle:

        lower' = f - k * (f - lower)        (the lower half-width times k)
        upper' = f + k * (upper - f)        (the upper half-width times k)

    k = 1 is the raw band, k < 1 is narrower, k > 1 is wider. An asymmetric band stays asymmetric.

Why
    SARIMA's raw band covered 80.33% (2024-H2), 91.00% (2025-H1) and 96.67% (2025-H2), so on the
    two later windows it is wider than it needs to be and misses the report's 75-85% rule. A single
    k is the simplest possible fix, and this script checks whether it would have helped.

How k is chosen (no peeking at the test window)
    k is chosen only on windows that end by June 2025, then applied unchanged to the 2025-H2 test
    window (Jul-Dec 2025). Two variants:
        pooled_2024H2_2025H1   both earlier windows together (600 station-months)
        2025H1_only            only the most recent window (300), because 2024-H2 behaved
                               differently (its raw band was already about right)
    On the k grid 0.30, 0.31, ..., 2.00 the script reports
        chosen k   the smallest k whose coverage on the fitting rows is at least 80%
                   (coverage only grows with k, so this is well defined)
        closest k  the k whose coverage is closest to 80% (ties: the smaller k); it can land a bit
                   below 80%
    The chosen k is the one applied to the test window. If no k on the grid reaches 80%, the
    chosen k is null and the reason is written instead.

This is an evaluation only. Nothing here changes the API or the website: the API still serves
SARIMA's raw band. The point is to report honestly whether a simple fix, fitted on data to June
2025, would have brought the test-window coverage into 75-85%.

Input: docs/window_forecasts.csv (scripts/window_forecasts.py). Nothing is refit, so this runs in
about a second. Before anything is written, the raw coverage from the CSV is checked against
coverage_own_band in website/data/backtest_windows.json (the run stops on a mismatch).

Run from the repository root:
    uv run python scripts/band_scaling.py
Writes docs/band_scaling.json. Nothing in it carries a timestamp, so reruns write the same bytes.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evaluation.metrics import coverage  # noqa: E402

WINDOW_FORECASTS = Path("docs/window_forecasts.csv")
BACKTEST_JSON = Path("website/data/backtest_windows.json")
OUT = Path("docs/band_scaling.json")
COMMAND = "uv run python scripts/band_scaling.py"

MODELS = ["SARIMA", "Prophet"]            # the two models with their own band
WINDOWS = ["2024-H2", "2025-H1", "2025-H2"]
TEST_WINDOW = "2025-H2"                   # never used to choose k
# Each variant: a name and the windows k is fitted on (all end by June 2025).
VARIANTS = {
    "pooled_2024H2_2025H1": ["2024-H2", "2025-H1"],
    "2025H1_only": ["2025-H1"],
}
TARGET = 80.0                             # nominal coverage of a p10-p90 band, in percent
RULE_LOW, RULE_HIGH = 75.0, 85.0          # the report's acceptance range for coverage
# The k grid as whole hundredths (30 = 0.30), so there is no floating-point drift in the steps.
K_GRID = [i / 100 for i in range(30, 201)]


# ── The scaling itself ─────────────────────────────────────────────────────────

def scale_band(forecast, lower, upper, k: float) -> tuple[np.ndarray, np.ndarray]:
    """Return (lower', upper'): each half-width around the forecast multiplied by k."""
    f = np.asarray(forecast, dtype=float)
    lo = np.asarray(lower, dtype=float)
    hi = np.asarray(upper, dtype=float)
    new_lower = f - k * (f - lo)   # distance below the forecast, times k
    new_upper = f + k * (hi - f)   # distance above the forecast, times k
    return new_lower, new_upper


def band_stats(rows: pd.DataFrame, k: float) -> dict:
    """Coverage (%), average width (riders) and average width as % of the forecast, at factor k."""
    lo, hi = scale_band(rows["forecast"], rows["lower"], rows["upper"], k)
    actual = rows["actual"].to_numpy(dtype=float)
    width = hi - lo
    return {
        "coverage_pct": coverage(actual, lo, hi),
        "mean_width": float(width.mean()),
        # Each row's width divided by its own forecast, then averaged over the rows.
        "mean_width_pct_of_forecast": float((width / rows["forecast"].to_numpy(dtype=float)).mean() * 100),
    }


# ── Choosing k ─────────────────────────────────────────────────────────────────

def choose_k(rows: pd.DataFrame, grid: list[float] = K_GRID, target: float = TARGET) -> dict:
    """On the fitting rows: the smallest k with coverage >= target, and the k closest to target.

    Returns {"chosen_k", "chosen_k_coverage_pct", "closest_k", "closest_k_coverage_pct"}.
    chosen_k is None if no k on the grid reaches the target.
    """
    covs = [band_stats(rows, k)["coverage_pct"] for k in grid]
    # Smallest k that reaches the target (the grid is in increasing order).
    reaching = [i for i, c in enumerate(covs) if c >= target]
    chosen = reaching[0] if reaching else None
    # Closest to the target; min() keeps the first (smaller) k on a tie.
    closest = min(range(len(grid)), key=lambda i: abs(covs[i] - target))
    return {
        "chosen_k": grid[chosen] if chosen is not None else None,
        "chosen_k_coverage_pct": covs[chosen] if chosen is not None else None,
        "closest_k": grid[closest],
        "closest_k_coverage_pct": covs[closest],
    }


# ── Loading and checks ─────────────────────────────────────────────────────────

def load_rows(path: Path = WINDOW_FORECASTS) -> pd.DataFrame:
    """The SARIMA and Prophet rows of docs/window_forecasts.csv, with a check that each band
    contains its own forecast (otherwise a half-width would be negative)."""
    frame = pd.read_csv(path, dtype={"station": str})
    rows = frame[frame["model"].isin(MODELS)].reset_index(drop=True)
    if rows[["forecast", "actual", "lower", "upper"]].isna().any().any():
        raise ValueError("SARIMA and Prophet rows must all have forecast, actual, lower and upper")
    outside = (rows["lower"] > rows["forecast"]) | (rows["forecast"] > rows["upper"])
    if outside.any():
        raise ValueError(f"{int(outside.sum())} rows have a forecast outside their own band")
    return rows


def check_raw_coverage(rows: pd.DataFrame, backtest: dict) -> None:
    """Raw (k = 1) coverage from the CSV must equal the published coverage_own_band."""
    published = {(r["window"], r["model"]): r["coverage_own_band"] for r in backtest["rows"]}
    for model in MODELS:
        for window in WINDOWS:
            sub = rows[(rows["model"] == model) & (rows["window"] == window)]
            got = round(band_stats(sub, 1.0)["coverage_pct"], 2)
            want = published[(window, model)]
            if got != want:
                raise RuntimeError(f"{model} {window}: raw coverage {got} from the CSV vs {want} published")


# ── The run ────────────────────────────────────────────────────────────────────

def _r(x):
    """Round to 2 decimals for the JSON (None stays None)."""
    return None if x is None else round(float(x), 2)


def _summary(stats: dict) -> dict:
    """One before/after entry: rounded numbers plus whether coverage is inside 75-85%."""
    return {
        "coverage_pct": _r(stats["coverage_pct"]),
        "within_75_85": bool(RULE_LOW <= stats["coverage_pct"] <= RULE_HIGH),
        "mean_width": _r(stats["mean_width"]),
        "mean_width_pct_of_forecast": _r(stats["mean_width_pct_of_forecast"]),
    }


def evaluate_model(rows: pd.DataFrame, model: str) -> dict:
    """Both variants for one model: chosen k, closest k, and before/after on every window."""
    m = rows[rows["model"] == model]
    variants = {}
    for name, fit_windows in VARIANTS.items():
        if TEST_WINDOW in fit_windows:
            raise ValueError("the test window must never be used to choose k")
        fit_rows = m[m["window"].isin(fit_windows)]
        pick = choose_k(fit_rows)
        k = pick["chosen_k"]
        by_window = []
        for window in WINDOWS:
            w_rows = m[m["window"] == window]
            before = band_stats(w_rows, 1.0)
            entry = {
                "window": window,
                "role": "held out (test)" if window == TEST_WINDOW
                        else ("fitted here (k chosen on it)" if window in fit_windows else "not used"),
                "n": int(len(w_rows)),
                "before": _summary(before),
                "after": _summary(band_stats(w_rows, k)) if k is not None else None,
            }
            by_window.append(entry)
        variants[name] = {
            "fit_windows": fit_windows,
            "fit_rows": int(len(fit_rows)),
            "chosen_k": k,
            "chosen_k_fit_coverage_pct": _r(pick["chosen_k_coverage_pct"]),
            "chosen_k_note": None if k is not None else
                f"no k in {K_GRID[0]:.2f}..{K_GRID[-1]:.2f} reaches {TARGET:g}% on the fitting rows",
            "closest_k": pick["closest_k"],
            "closest_k_fit_coverage_pct": _r(pick["closest_k_coverage_pct"]),
            "closest_k_test": _summary(band_stats(m[m["window"] == TEST_WINDOW], pick["closest_k"])),
            "by_window": by_window,
        }
    return variants


def run(rows: pd.DataFrame, backtest: dict) -> dict:
    check_raw_coverage(rows, backtest)
    return {
        "generated_by": "scripts/band_scaling.py",
        "command": COMMAND,
        "inputs": [str(WINDOW_FORECASTS), str(BACKTEST_JSON)],
        "evaluation_only": ("nothing here changes the API or the website: the API still serves SARIMA's "
                            "raw p10-p90 band"),
        "method": {
            "scaling": "lower' = f - k (f - lower), upper' = f + k (upper - f), f = the point forecast",
            "k_grid": f"{K_GRID[0]:.2f} to {K_GRID[-1]:.2f} in steps of 0.01",
            "chosen_k": f"the smallest k whose coverage on the fitting rows is at least {TARGET:g}%; "
                        "it is the k applied to the test window",
            "closest_k": f"the k whose coverage on the fitting rows is closest to {TARGET:g}% "
                         "(ties: the smaller k); may be below the target",
            "test_window": f"{TEST_WINDOW} (Jul-Dec 2025) is never used to choose k",
            "variants": {name: f"k fitted on {' + '.join(ws)}" for name, ws in VARIANTS.items()},
        },
        "definitions": {
            "coverage_pct": "share of station-months with lower' <= actual <= upper', in percent "
                            "(evaluation.metrics.coverage)",
            "within_75_85": f"coverage_pct between {RULE_LOW:g} and {RULE_HIGH:g} inclusive (the report's rule)",
            "mean_width": "average of (upper' - lower') over the window's station-months, in riders per month",
            "mean_width_pct_of_forecast": "average of (upper' - lower') / forecast * 100 over the station-months",
            "before": "the model's raw band (k = 1)",
            "after": "the band scaled by the variant's chosen k",
            "closest_k_test": "the test window scaled by closest_k instead (for comparison only)",
        },
        "models": {model: evaluate_model(rows, model) for model in MODELS},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate one width factor k for the SARIMA and Prophet bands")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    rows = load_rows()
    backtest = json.loads(BACKTEST_JSON.read_text(encoding="utf-8"))
    result = run(rows, backtest)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for model, variants in result["models"].items():
        for name, v in variants.items():
            print(f"{model} {name}: chosen k = {v['chosen_k']} (fit coverage {v['chosen_k_fit_coverage_pct']}%), "
                  f"closest k = {v['closest_k']} ({v['closest_k_fit_coverage_pct']}%)")
            for w in v["by_window"]:
                b, a = w["before"], w["after"]
                after = (f"{a['coverage_pct']:.2f}%, width {a['mean_width']:.0f} ({a['mean_width_pct_of_forecast']:.1f}%)"
                         if a else "n/a")
                print(f"  {w['window']} [{w['role']}]: before {b['coverage_pct']:.2f}%, width {b['mean_width']:.0f} "
                      f"({b['mean_width_pct_of_forecast']:.1f}%) -> after {after}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
