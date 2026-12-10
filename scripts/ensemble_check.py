#!/usr/bin/env python3
"""After-the-fact check: does a plain average of SARIMA and the pooled regression beat SARIMA?

This is NOT a tuned model and NOT on the leaderboard. It was run after every result was known,
to answer one reviewer question. The two forecasts get equal weight (0.5 each); no weight, model
or window was chosen by looking at these numbers.

For every station-month at all three forecast origins:
    ensemble = (SARIMA forecast + pooled forecast) / 2
SARIMA's forecasts come from docs/window_forecasts.csv (scripts/window_forecasts.py) and the
pooled regression's from docs/pooled_forecasts.csv (scripts/pooled_baseline.py). Nothing is refit.

Per window it reports:
  - WAPE of SARIMA, the pooled regression and the ensemble;
  - the number of stations (of 50) where the ensemble's six-month WAPE is lower than SARIMA's;
  - an exact two-sided Wilcoxon signed-rank test of SARIMA minus the ensemble, one pair per
    station, done exactly as scripts/significance.py does it (its functions are reused).

Run from the repository root:
    uv run python scripts/ensemble_check.py
Writes docs/ensemble_check.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

# Reuse scripts/significance.py (same WAPE, per-station WAPE, Wilcoxon and input checks), so
# this check cannot drift from the published tests. scripts/ is not a package, so put it on the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import significance as sig  # noqa: E402

OUT = Path("docs/ensemble_check.json")
COMMAND = "uv run python scripts/ensemble_check.py"
KEY = ["window", "station", "month"]
NOTE = ("After-the-fact check, run once all results were known. Equal weights (0.5 SARIMA + 0.5 pooled) "
        "fixed in advance; no weights were tuned and nothing here is on the leaderboard.")


def average_forecasts(sarima: pd.DataFrame, pooled: pd.DataFrame) -> pd.DataFrame:
    """One row per window, station and month: the actual, SARIMA, pooled and their plain average.

    Both inputs have the columns of docs/window_forecasts.csv (window, station, month, forecast,
    actual, ...). Raises ValueError if they do not cover the same rows with the same actuals.
    """
    both = sarima[KEY + ["actual", "forecast"]].merge(
        pooled[KEY + ["actual", "forecast"]], on=KEY, how="inner",
        validate="one_to_one", suffixes=("_sarima", "_pooled"))
    if len(both) != len(sarima) or len(both) != len(pooled):
        raise ValueError("SARIMA and pooled forecasts do not cover the same station-months")
    if not (both["actual_sarima"] == both["actual_pooled"]).all():
        raise ValueError("SARIMA and pooled files disagree on an actual")
    return pd.DataFrame({
        "window": both["window"],
        "station_id": both["station"],   # significance.station_wape groups by station_id
        "month": both["month"],
        "actual": both["actual_sarima"],
        "SARIMA": both["forecast_sarima"],
        "pooled": both["forecast_pooled"],
        "ensemble": (both["forecast_sarima"] + both["forecast_pooled"]) / 2,  # the whole "model"
    })


def window_result(rows: pd.DataFrame, window: str) -> dict:
    """WAPEs, ensemble wins over SARIMA, and the station-level Wilcoxon for one window."""
    g = rows[rows["window"] == window]
    per_station = {m: sig.station_wape(g, m) for m in ("SARIMA", "ensemble")}
    diff = per_station["SARIMA"] - per_station["ensemble"]   # positive = ensemble better
    test = sig.paired_wilcoxon(diff.to_numpy(), method="exact")
    return {
        "window": window,
        "role": sig.WINDOW_ROLES.get(window, ""),
        "n_rows": int(len(g)),
        "sarima_wape_pct": round(sig.wape(g["actual"], g["SARIMA"]), 2),
        "pooled_wape_pct": round(sig.wape(g["actual"], g["pooled"]), 2),
        "ensemble_wape_pct": round(sig.wape(g["actual"], g["ensemble"]), 2),
        # paired_wilcoxon counts from SARIMA's side: "comparator_better" = ensemble wins.
        "stations_ensemble_beats_sarima": test["comparator_better"],
        "stations_sarima_beats_ensemble": test["sarima_better"],
        "wilcoxon_vs_sarima": test,
    }


def build() -> dict:
    frame = pd.read_csv(sig.WINDOW_FORECASTS, dtype={"station": str})
    pooled = pd.read_csv(sig.POOLED_FORECASTS, dtype={"station": str})
    # The same input check significance.py runs: the pooled file matches pooled_baseline.json.
    sig.check_pooled_forecasts(pooled, frame, json.loads(sig.POOLED_JSON.read_text(encoding="utf-8")))
    rows = average_forecasts(frame[frame["model"] == "SARIMA"], pooled)
    windows = sorted(rows["window"].unique())
    return {
        "generated_by": "scripts/ensemble_check.py",
        "command": COMMAND,
        "after_the_fact": True,
        "note": NOTE,
        "inputs": [str(sig.WINDOW_FORECASTS), str(sig.POOLED_FORECASTS), str(sig.POOLED_JSON)],
        "definitions": {
            "ensemble": "(SARIMA forecast + pooled regression forecast) / 2, per station-month",
            "wape": "sum |forecast - actual| / sum actual * 100, pooled over the window's 300 rows",
            "stations_ensemble_beats_sarima": "stations (of 50) where the ensemble's six-month WAPE is lower than SARIMA's",
            "wilcoxon_vs_sarima": ("two-sided Wilcoxon signed-rank, exact null, one pair per station: SARIMA's "
                                   "six-month WAPE minus the ensemble's (scipy.stats.wilcoxon, as in "
                                   "scripts/significance.py); sarima_better / comparator_better count stations "
                                   "where SARIMA / the ensemble has the lower WAPE"),
        },
        "by_window": [window_result(rows, w) for w in windows],
        "caveats": [
            "Not a pre-registered model: it was tried after SARIMA and the pooled regression had been scored.",
            "2024-H2 is the window the pooled regression's ridge lambda was tuned on.",
            sig.CAVEATS[0],  # stations are not independent, so the p-values overstate the evidence
            "These three tests are not counted in significance.json's Bonferroni correction.",
        ],
    }


def main() -> int:
    result = build()
    OUT.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for r in result["by_window"]:
        print(f"{r['window']}: SARIMA {r['sarima_wape_pct']:.2f}%, pooled {r['pooled_wape_pct']:.2f}%, "
              f"average {r['ensemble_wape_pct']:.2f}%; average beats SARIMA at "
              f"{r['stations_ensemble_beats_sarima']}/50 stations, p = {r['wilcoxon_vs_sarima']['p_value']:.3g}")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
