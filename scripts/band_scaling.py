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

This is an evaluation only. Nothing here changes the API or the website. (The band both have
served since 2026-12-09, SARIMA's own band narrowed by k = 0.75, comes from
scripts/calibrate_sarima_2026.py, not from this file.) The point is to report honestly whether a simple fix, fitted on data to June
2025, would have brought the test-window coverage into 75-85%.

How sure are the coverage numbers? (station-cluster bootstrap)
    Each window has only 300 station-months, and the 6 months of one station are correlated (a
    station that is busier than forecast in July usually is in August too). So every coverage
    figure also gets a 95% interval from a bootstrap that resamples whole stations:
        1. draw 50 stations from the 50, with replacement (some appear twice, some not at all);
        2. take all of each drawn station's rows together (6 months per window, 12 for the
           pooled fitting rows) and recompute coverage on them;
        3. repeat 2,000 times; the 2.5th and 97.5th percentiles of the 2,000 coverages are the
           interval.
    One table of draws (fixed seed) is shared by every figure, so reruns give the same bytes and
    two figures can be compared resample by resample (a paired difference). k is held fixed in
    every resample, and a shock that hits all stations in the same month is not captured, so read
    the intervals as the least uncertainty there is, not the most.

Prophet comparison
    Prophet's published test band is a calibrated one (rolling-origin conformal, 74.0% in
    website/data/model_comparison.json and docs/interval-calibration.md). The script recomputes that
    74.0% from website/data/forecasts_prophet.json and compares it with the simple k bands on the
    same bootstrap draws.

Input: docs/window_forecasts.csv (scripts/window_forecasts.py). Nothing is refit, so this runs in
about a second. Before anything is written, the raw coverage from the CSV is checked against
coverage_own_band in website/data/backtest_windows.json, and the calibrated Prophet coverage
against website/data/model_comparison.json (the run stops on a mismatch).

Run from the repository root:
    uv run python scripts/band_scaling.py
Writes docs/band_scaling.json. Nothing in it carries a timestamp, so reruns write the same bytes.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evaluation.metrics import coverage  # noqa: E402

WINDOW_FORECASTS = Path("docs/window_forecasts.csv")
BACKTEST_JSON = Path("website/data/backtest_windows.json")
PROPHET_FORECASTS = Path("website/data/forecasts_prophet.json")   # Prophet's calibrated test band
MODEL_COMPARISON = Path("website/data/model_comparison.json")     # its published test coverage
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
N_RESAMPLES = 2000                        # bootstrap resamples
SEED = 163                                # fixed seed, so the intervals are the same on every run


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


# ── Station-cluster bootstrap ──────────────────────────────────────────────────

def station_draws(n_stations: int, n_resamples: int = N_RESAMPLES, seed: int = SEED) -> np.ndarray:
    """A (n_resamples x n_stations) table of station positions drawn with replacement.

    Row r lists the stations in resample r. It is drawn once and shared by every coverage figure,
    so a rerun gives the same intervals and two figures can be compared resample by resample.
    """
    rng = np.random.default_rng(seed)
    return rng.integers(0, n_stations, size=(n_resamples, n_stations))


def covered_by_station(rows: pd.DataFrame, covered, stations: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """Per station (in the order of `stations`): how many of its rows are covered, and how many rows.

    Keeping a station's rows together is what makes this a cluster bootstrap: a resample draws
    whole stations, never single months.
    """
    per = (pd.DataFrame({"station": rows["station"].to_numpy(), "covered": np.asarray(covered, dtype=int)})
           .groupby("station")["covered"].agg(["sum", "count"])
           .reindex(stations))
    if per.isna().any().any():
        raise ValueError("every station must have rows in each window")
    return per["sum"].to_numpy(dtype=float), per["count"].to_numpy(dtype=float)


def resampled_coverage(hits: np.ndarray, n: np.ndarray, draws: np.ndarray) -> np.ndarray:
    """Coverage (%) in each resample: covered rows of the drawn stations / all their rows."""
    return hits[draws].sum(axis=1) / n[draws].sum(axis=1) * 100


def interval_95(values: np.ndarray) -> list[float]:
    """The middle 95% of the resampled values: [2.5th percentile, 97.5th percentile], rounded."""
    low, high = np.percentile(values, [2.5, 97.5])
    return [_r(low), _r(high)]


def is_covered(rows: pd.DataFrame, k: float) -> np.ndarray:
    """True for each row whose actual lies inside its band scaled by k."""
    lo, hi = scale_band(rows["forecast"], rows["lower"], rows["upper"], k)
    actual = rows["actual"].to_numpy(dtype=float)
    return (actual >= lo) & (actual <= hi)


def coverage_interval(rows: pd.DataFrame, k: float, stations: list[str], draws: np.ndarray) -> list[float]:
    """95% station-cluster bootstrap interval for the coverage of `rows` at factor k."""
    hits, n = covered_by_station(rows, is_covered(rows, k), stations)
    return interval_95(resampled_coverage(hits, n, draws))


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


def station_list(rows: pd.DataFrame) -> list[str]:
    """The stations, sorted, after checking every model and window has the same ones with the same
    number of months (the bootstrap draws positions in this list)."""
    stations = sorted(rows["station"].unique())
    for (model, window), sub in rows.groupby(["model", "window"]):
        counts = sub["station"].value_counts()
        if sorted(counts.index) != stations or counts.nunique() != 1:
            raise ValueError(f"{model} {window}: stations or months per station differ from the other windows")
    return stations


def load_prophet_calibrated(rows: pd.DataFrame, forecasts: list[dict], comparison: list[dict]) -> pd.DataFrame:
    """Prophet's test rows with its published calibrated (conformal) band as lower/upper.

    Checks, so the comparison is with exactly the band the website reports:
      - all 300 test rows match a published forecast on (station, month);
      - the published raw band (p10_raw, p90_raw) is the CSV's band;
      - coverage of the calibrated band equals Coverage_pct in model_comparison.json (74.0).
    """
    test = rows[(rows["model"] == "Prophet") & (rows["window"] == TEST_WINDOW)]
    pub = pd.DataFrame(forecasts).rename(columns={"station_id": "station"})
    pub["station"] = pub["station"].astype(str)
    joined = test.merge(pub[["station", "month", "p10", "p90", "p10_raw", "p90_raw", "interval_method"]],
                        on=["station", "month"], how="inner")
    if len(joined) != len(test):
        raise RuntimeError(f"{len(joined)} of {len(test)} Prophet test rows have a published forecast")
    if not (np.allclose(joined["p10_raw"], joined["lower"], atol=1.0)
            and np.allclose(joined["p90_raw"], joined["upper"], atol=1.0)):
        raise RuntimeError("the published raw Prophet band differs from docs/window_forecasts.csv")
    calibrated = joined.assign(lower=joined["p10"], upper=joined["p90"])
    got = round(band_stats(calibrated, 1.0)["coverage_pct"], 1)
    want = next(r["Coverage_pct"] for r in comparison if r["model"] == "Prophet")
    if got != want:
        raise RuntimeError(f"Prophet calibrated coverage {got} vs {want} published")
    return calibrated


# ── The run ────────────────────────────────────────────────────────────────────

def _r(x):
    """Round to 2 decimals for the JSON (None stays None)."""
    return None if x is None else round(float(x), 2)


def _summary(stats: dict, ci: list[float]) -> dict:
    """One before/after entry: rounded numbers, the coverage's 95% bootstrap interval, and whether
    coverage is inside 75-85%."""
    return {
        "coverage_pct": _r(stats["coverage_pct"]),
        "coverage_95ci_pct": ci,
        "within_75_85": bool(RULE_LOW <= stats["coverage_pct"] <= RULE_HIGH),
        "mean_width": _r(stats["mean_width"]),
        "mean_width_pct_of_forecast": _r(stats["mean_width_pct_of_forecast"]),
    }


def evaluate_model(rows: pd.DataFrame, model: str, stations: list[str] | None = None,
                   draws: np.ndarray | None = None) -> dict:
    """Both variants for one model: chosen k, closest k, and before/after on every window, each
    coverage with its 95% station-cluster bootstrap interval."""
    m = rows[rows["model"] == model]
    if stations is None:
        stations = station_list(m)
    if draws is None:
        draws = station_draws(len(stations))

    def stats_and_ci(sub: pd.DataFrame, k: float) -> dict:
        return _summary(band_stats(sub, k), coverage_interval(sub, k, stations, draws))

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
            entry = {
                "window": window,
                "role": "held out (test)" if window == TEST_WINDOW
                        else ("fitted here (k chosen on it)" if window in fit_windows else "not used"),
                "n": int(len(w_rows)),
                "before": stats_and_ci(w_rows, 1.0),
                "after": stats_and_ci(w_rows, k) if k is not None else None,
            }
            by_window.append(entry)
        variants[name] = {
            "fit_windows": fit_windows,
            "fit_rows": int(len(fit_rows)),
            "chosen_k": k,
            "chosen_k_fit_coverage_pct": _r(pick["chosen_k_coverage_pct"]),
            # On the fitting rows a station's months in both windows are drawn together.
            "chosen_k_fit_coverage_95ci_pct": (coverage_interval(fit_rows, k, stations, draws)
                                               if k is not None else None),
            "chosen_k_note": None if k is not None else
                f"no k in {K_GRID[0]:.2f}..{K_GRID[-1]:.2f} reaches {TARGET:g}% on the fitting rows",
            "closest_k": pick["closest_k"],
            "closest_k_fit_coverage_pct": _r(pick["closest_k_coverage_pct"]),
            "closest_k_fit_coverage_95ci_pct": coverage_interval(fit_rows, pick["closest_k"], stations, draws),
            "closest_k_test": stats_and_ci(m[m["window"] == TEST_WINDOW], pick["closest_k"]),
            "by_window": by_window,
        }
    return variants


def _window(variant: dict, window: str) -> dict:
    return next(w for w in variant["by_window"] if w["window"] == window)


def reading_rule(sarima: dict) -> str:
    """Plain-words rule for planners, built from the SARIMA numbers so it cannot drift from them.

    The band described is SARIMA's raw band (k = 1): the API served it until 2026-12-09 and still
    returns it as p10_raw/p90_raw. The published band is narrower (k = 0.75, which passed its
    validation on Jan-Jun 2026; docs/sarima_calibration_2026.json). The first range is the raw
    band's coverage on the two recent windows (2025-H1, 2025-H2); the bootstrap range runs from the lowest to the highest end of their
    95% intervals. The k = 0.87 results show that even a 13% narrower band still over-covers there.
    """
    v = sarima["pooled_2024H2_2025H1"]
    h1, h2, old = _window(v, "2025-H1"), _window(v, "2025-H2"), _window(v, "2024-H2")
    low = min(h1["before"]["coverage_95ci_pct"][0], h2["before"]["coverage_95ci_pct"][0])
    high = max(h1["before"]["coverage_95ci_pct"][1], h2["before"]["coverage_95ci_pct"][1])
    # The point estimates on the two recent windows, rounded down and up to whole percents.
    lo_pt = math.floor(min(h1["before"]["coverage_pct"], h2["before"]["coverage_pct"]))
    hi_pt = math.ceil(max(h1["before"]["coverage_pct"], h2["before"]["coverage_pct"]))

    def show(entry: dict) -> str:
        lo, hi = entry["coverage_95ci_pct"]
        return f"{entry['coverage_pct']:.1f}% (95% interval {lo:.1f}-{hi:.1f}%)"

    return (
        f"This rule is for SARIMA's raw P10-P90 band (k = 1; p10_raw/p90_raw in the API). The published "
        f"band is the raw band narrowed by k = 0.75, which passed validation on Jan-Jun 2026 (83.7% "
        f"coverage; see docs/sarima_calibration_2026.json). Read the raw band as a wide band that contains roughly {lo_pt:.0f}-{hi_pt:.0f}% of actuals on recent "
        f"windows (bootstrap range {low:.0f}-{high:.0f}%), not as an 80% band. It covered {show(h1['before'])} in 2025-H1 and "
        f"{show(h2['before'])} in 2025-H2; even narrowed by k = {v['chosen_k']:.2f} (chosen on data to "
        f"June 2025) it still covered {show(h1['after'])} and {show(h2['after'])}. So an actual outside "
        f"the band is uncommon and worth a look, and the band overstates the real uncertainty. In 2024-H2 the "
        f"same band covered {old['before']['coverage_pct']:.1f}%, so coverage moves more between "
        f"half-years than these station-level intervals show."
    )


def prophet_comparison(rows: pd.DataFrame, calibrated: pd.DataFrame, prophet: dict,
                       stations: list[str], draws: np.ndarray) -> dict:
    """Prophet on the test window: its published conformal band vs the two simple-k bands.

    The differences are paired: in each resample the same stations are drawn for both bands.
    """
    test = rows[(rows["model"] == "Prophet") & (rows["window"] == TEST_WINDOW)]
    # Per-resample coverage of the published calibrated band (k = 1 on its own p10/p90).
    cal_hits, cal_n = covered_by_station(calibrated, is_covered(calibrated, 1.0), stations)
    cal_boot = resampled_coverage(cal_hits, cal_n, draws)
    cal_cov = band_stats(calibrated, 1.0)["coverage_pct"]
    out = {
        "test_window": TEST_WINDOW,
        "n": int(len(test)),
        "conformal_calibrated": {
            "source": f"{PROPHET_FORECASTS} (p10, p90); coverage as in {MODEL_COMPARISON} and "
                      "docs/interval-calibration.md",
            "interval_method": str(calibrated["interval_method"].iloc[0]),
            "coverage_pct": _r(cal_cov),
            "coverage_95ci_pct": interval_95(cal_boot),
            "within_75_85": bool(RULE_LOW <= cal_cov <= RULE_HIGH),
        },
    }
    for name, fit_windows in VARIANTS.items():
        k = prophet[name]["chosen_k"]
        hits, n = covered_by_station(test, is_covered(test, k), stations)
        boot = resampled_coverage(hits, n, draws)
        cov = band_stats(test, k)["coverage_pct"]
        out[f"simple_k_{name}"] = {
            "k": k,
            "fit_windows": fit_windows,
            "coverage_pct": _r(cov),
            "coverage_95ci_pct": interval_95(boot),
            "within_75_85": bool(RULE_LOW <= cov <= RULE_HIGH),
            "minus_conformal_pct_points": _r(cov - cal_cov),
            "minus_conformal_95ci_pct_points": interval_95(boot - cal_boot),
        }
    pooled, h1 = out["simple_k_pooled_2024H2_2025H1"], out["simple_k_2025H1_only"]
    cal = out["conformal_calibrated"]
    out["reading"] = (
        f"The simple factor k = {pooled['k']:.2f} (fitted on 2024-H2 + 2025-H1) gives {pooled['coverage_pct']:.1f}% "
        f"on test, inside 75-85%, against {cal['coverage_pct']:.1f}% for the conformal band. But its interval is "
        f"{pooled['coverage_95ci_pct'][0]:.1f}-{pooled['coverage_95ci_pct'][1]:.1f}% and the conformal band's is "
        f"{cal['coverage_95ci_pct'][0]:.1f}-{cal['coverage_95ci_pct'][1]:.1f}%; the paired difference is "
        f"{pooled['minus_conformal_pct_points']:+.1f} points ({pooled['minus_conformal_95ci_pct_points'][0]:+.1f} to "
        f"{pooled['minus_conformal_95ci_pct_points'][1]:+.1f}). The 2025-H1-only variant (k = {h1['k']:.2f}) gives "
        f"{h1['coverage_pct']:.1f}%, outside the range. So 'inside 75-85%' holds for the point estimate of one "
        f"variant only: the two bands cannot be told apart on 300 station-months."
    )
    return out


def run(rows: pd.DataFrame, backtest: dict, prophet_forecasts: list[dict] | None = None,
        comparison: list[dict] | None = None) -> dict:
    check_raw_coverage(rows, backtest)
    stations = station_list(rows)
    draws = station_draws(len(stations))      # one table of draws for every figure below
    models = {model: evaluate_model(rows, model, stations, draws) for model in MODELS}
    result = {
        "generated_by": "scripts/band_scaling.py",
        "command": COMMAND,
        "inputs": [str(WINDOW_FORECASTS), str(BACKTEST_JSON)],
        "comparison_inputs": [str(PROPHET_FORECASTS), str(MODEL_COMPARISON)],
        "evaluation_only": ("nothing here changes the API or the website; the narrowed SARIMA band both "
                            "serve comes from scripts/calibrate_sarima_2026.py "
                            "(docs/sarima_calibration_2026.json), not from this file"),
        "method": {
            "scaling": "lower' = f - k (f - lower), upper' = f + k (upper - f), f = the point forecast",
            "k_grid": f"{K_GRID[0]:.2f} to {K_GRID[-1]:.2f} in steps of 0.01",
            "chosen_k": f"the smallest k whose coverage on the fitting rows is at least {TARGET:g}%; "
                        "it is the k applied to the test window",
            "closest_k": f"the k whose coverage on the fitting rows is closest to {TARGET:g}% "
                         "(ties: the smaller k); may be below the target",
            "test_window": f"{TEST_WINDOW} (Jul-Dec 2025) is never used to choose k",
            "variants": {name: f"k fitted on {' + '.join(ws)}" for name, ws in VARIANTS.items()},
            "bootstrap": {
                "what": f"station-cluster bootstrap: draw the {len(stations)} stations with replacement and "
                        "keep all of a drawn station's months together (6 per window, 12 on the pooled "
                        "fitting rows), because months of one station are correlated",
                "resamples": N_RESAMPLES,
                "seed": SEED,
                "interval": "2.5th to 97.5th percentile of the resampled coverages (percentile method)",
                "shared_draws": "one table of draws is used for every figure, so differences are paired",
                "limits": "k is held fixed in every resample (the uncertainty of choosing k is not included), "
                          "and a shock that hits all stations in the same month is not captured, so the "
                          "intervals are the least uncertainty there is",
            },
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
            "coverage_95ci_pct": "[low, high] 95% station-cluster bootstrap interval of the coverage next to it",
        },
        "models": models,
        "reading_rule": reading_rule(models["SARIMA"]),
    }
    if prophet_forecasts is not None and comparison is not None:
        calibrated = load_prophet_calibrated(rows, prophet_forecasts, comparison)
        result["prophet_comparison"] = prophet_comparison(rows, calibrated, models["Prophet"], stations, draws)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate one width factor k for the SARIMA and Prophet bands")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    rows = load_rows()
    backtest = json.loads(BACKTEST_JSON.read_text(encoding="utf-8"))
    prophet_forecasts = json.loads(PROPHET_FORECASTS.read_text(encoding="utf-8"))
    comparison = json.loads(MODEL_COMPARISON.read_text(encoding="utf-8"))
    result = run(rows, backtest, prophet_forecasts, comparison)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def ci(entry: dict) -> str:
        return f"[{entry['coverage_95ci_pct'][0]:.2f}, {entry['coverage_95ci_pct'][1]:.2f}]"

    for model, variants in result["models"].items():
        for name, v in variants.items():
            print(f"{model} {name}: chosen k = {v['chosen_k']} (fit coverage {v['chosen_k_fit_coverage_pct']}%), "
                  f"closest k = {v['closest_k']} ({v['closest_k_fit_coverage_pct']}%)")
            for w in v["by_window"]:
                b, a = w["before"], w["after"]
                after = (f"{a['coverage_pct']:.2f}% {ci(a)}, width {a['mean_width']:.0f} "
                         f"({a['mean_width_pct_of_forecast']:.1f}%)" if a else "n/a")
                print(f"  {w['window']} [{w['role']}]: before {b['coverage_pct']:.2f}% {ci(b)}, width "
                      f"{b['mean_width']:.0f} ({b['mean_width_pct_of_forecast']:.1f}%) -> after {after}")
    print("reading rule:", result["reading_rule"])
    print("Prophet:", result["prophet_comparison"]["reading"])
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
