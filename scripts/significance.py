#!/usr/bin/env python3
"""Paired significance tests and per-origin baselines, from the committed website data only.

Nothing is refit: every number comes from website/data/*.json, docs/window_forecasts.csv (the
per-station-month forecasts saved by scripts/window_forecasts.py) and docs/pooled_forecasts.csv
(the same for the pooled regression, saved by scripts/pooled_baseline.py), so this runs in seconds
and anyone can reproduce docs/significance.json from a fresh clone.

1. Simple baselines at all three forecast origins (the windows in backtest_windows.json):
     persistence    : every month of the window = the station's last observed month (the origin)
     seasonal naive : every month = the same station's value 12 months earlier
   Both are computed from ridership_actuals.json. Seasonal naive is checked against the published
   backtest values, and the published SARIMA WAPE is shown beside them.

2. Stations won per window. Per-row forecasts of SARIMA, Prophet and seasonal naive are committed
   for the test window only (forecasts_*.json, Jul-Dec 2025), so the test window's counts are
   computed here and checked against backtest_windows.json. The two earlier windows' counts are
   read from backtest_windows.json ("stations_sarima_beats") and checked against
   docs/window_forecasts.csv. Persistence counts are reported for the test window only.

3. Two-sided Wilcoxon signed-rank tests of SARIMA against Prophet, persistence and seasonal naive,
   on the test window (the only window with per-row forecasts in website/data):
     station level (the headline): one pair per station, the station's own WAPE over its six
       months, SARIMA minus the comparator; n = 50, exact null distribution.
     row level: one pair per station-month, absolute error, SARIMA minus the comparator; n = 300,
       normal approximation. The six months of one station are not independent, so this p-value
       overstates the evidence; it is reported only beside the station-level one.
   These test-window numbers come from website/data/forecasts_*.json and are unchanged.

4. The same station-level test on every window ("tests_by_window"): SARIMA against Prophet, ETS,
   seasonal naive and the pooled regression, at all three origins, from docs/window_forecasts.csv
   and docs/pooled_forecasts.csv. Before testing, each window's WAPEs and station counts in those
   files are checked against backtest_windows.json and docs/pooled_baseline.json. The pooled
   comparison also carries a sign test (only which model wins each station, not by how much).

Run from the repository root:
    uv run python scripts/significance.py
Writes docs/significance.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import binomtest, wilcoxon

DATA = Path("website/data")
OUT = Path("docs/significance.json")
COMMAND = "uv run python scripts/significance.py"
TEST_WINDOW = "2025-H2"
# Committed per-row test-window forecasts, keyed by the model name in backtest_windows.json.
FORECAST_FILES = {
    "SARIMA": "forecasts_sarima.json",
    "Prophet": "forecasts_prophet.json",
    "SeasonalNaive": "forecasts_seasonal_naive.json",
}
# Short name -> model name as backtest_windows.json spells it.
BACKTEST_NAMES = {
    "Prophet": "Prophet",
    "Chronos1_ZeroShot": "Chronos1_ZeroShot (chronos-t5-small)",
    "SeasonalNaive": "SeasonalNaive",
}
COMPARATORS = ("Prophet", "Persistence", "SeasonalNaive")

# Per-station-month forecasts at all three origins (scripts/window_forecasts.py).
WINDOW_FORECASTS = Path("docs/window_forecasts.csv")
# The pooled regression's per-station-month forecasts (scripts/pooled_baseline.py), same columns,
# and the JSON whose WAPEs and station counts they must reproduce.
POOLED_FORECASTS = Path("docs/pooled_forecasts.csv")
POOLED_JSON = Path("docs/pooled_baseline.json")
POOLED = "pooled"   # its name in the model column
WINDOW_COMPARATORS = ("Prophet", "ETS", "SeasonalNaive")
WINDOW_ROLES = {
    "2024-H2": ("tuning window: SARIMA's order, Prophet's Fourier order, the ETS configuration and the "
                "pooled regression's ridge lambda were chosen on it"),
    "2025-H1": "untuned",
    "2025-H2": "test window (published holdout)",
}
CAVEATS = [
    ("The 50 stations are not independent: they share system-wide shocks (holidays, return-to-office, "
     "fare changes), so their WAPE differences are cross-sectionally correlated and the exact p-values, "
     "which assume independent stations, overstate the evidence."),
    ("Each p-value is conditional on one six-month window; a window is one draw of the conditions the "
     "models face, so a small p-value on one window does not show the ranking holds on other windows."),
    ("tests_by_window holds 12 tests (3 windows x 4 comparisons) with no multiple-comparison correction; "
     "a Bonferroni reading would require p < 0.05 / 12 = 0.0042."),
]


def wape(actual, forecast) -> float:
    """Pooled weighted absolute percentage error, in percent: sum|f - a| / sum|a| * 100."""
    a = np.asarray(actual, dtype=float)
    f = np.asarray(forecast, dtype=float)
    if a.shape != f.shape or a.size == 0:
        raise ValueError("actual and forecast must be non-empty and the same length")
    if not (np.isfinite(a).all() and np.isfinite(f).all()):
        raise ValueError("actual and forecast must be finite")
    total = np.abs(a).sum()
    if total == 0:
        raise ValueError("WAPE is undefined when every actual is zero")
    return float(np.abs(f - a).sum() / total * 100)


def months_between(first: str, last: str) -> list[str]:
    """'YYYY-MM' months from ``first`` to ``last``, inclusive."""
    return [p.strftime("%Y-%m") for p in pd.period_range(first, last, freq="M")]


def year_before(month: str) -> str:
    """'2025-07' -> '2024-07'."""
    return f"{int(month[:4]) - 1:04d}{month[4:]}"


def baseline_rows(actuals: pd.DataFrame, origin: str, months: list[str]) -> pd.DataFrame:
    """One row per station and month: the actual and the persistence and seasonal-naive forecasts.

    ``actuals`` has columns station_id, month ('YYYY-MM') and ridership. ``origin`` is the last
    month the forecaster may see; no forecast reads a later month. Raises KeyError if a needed
    month is missing.
    """
    a = actuals.set_index(["station_id", "month"])["ridership"]
    rows = []
    for station in sorted(actuals["station_id"].unique()):
        last = a[(station, origin)]
        for m in months:
            rows.append((station, m, a[(station, m)], last, a[(station, year_before(m))]))
    return pd.DataFrame(rows, columns=["station_id", "month", "actual", "Persistence", "SeasonalNaive"])


def station_wape(rows: pd.DataFrame, column: str) -> pd.Series:
    """Each station's own WAPE (percent) over its rows, indexed by station_id."""
    g = rows.assign(_ae=(rows[column] - rows["actual"]).abs()).groupby("station_id")
    return g["_ae"].sum() / g["actual"].sum() * 100


def paired_wilcoxon(diff, method: str) -> dict:
    """Two-sided Wilcoxon signed-rank test of ``diff`` (SARIMA minus comparator; negative = SARIMA better)."""
    d = np.asarray(diff, dtype=float)
    res = wilcoxon(d, alternative="two-sided", zero_method="wilcox", method=method)
    return {
        "n": int(d.size),
        "sarima_better": int((d < 0).sum()),
        "comparator_better": int((d > 0).sum()),
        "ties": int((d == 0).sum()),
        "statistic": float(res.statistic),
        "p_value": float(f"{res.pvalue:.4g}"),
        "method": method,
    }


def sign_test_p(sarima_better: int, comparator_better: int) -> float:
    """Two-sided sign test: if neither model were better, each station would be a fair coin flip.
    Ties are dropped. Uses only who wins each station, not by how much (the Wilcoxon test does)."""
    res = binomtest(sarima_better, sarima_better + comparator_better, p=0.5, alternative="two-sided")
    return float(f"{res.pvalue:.4g}")


def window_station_tests(frame: pd.DataFrame, windows: list[str],
                         comparators: tuple[str, ...] = WINDOW_COMPARATORS) -> list[dict]:
    """Station-level Wilcoxon of SARIMA against each of ``comparators`` on every window.

    ``frame`` has the columns of docs/window_forecasts.csv: window, station, month, model,
    forecast, actual. For each window, each model's six-month WAPE per station is computed and the
    test runs on SARIMA minus the comparator (n = number of stations, exact null distribution).
    Raises ValueError if a comparator lacks a station SARIMA has.
    """
    tests = []
    for window in windows:
        g = frame[frame["window"] == window].rename(columns={"station": "station_id"})
        per = {m: station_wape(g[g["model"] == m], "forecast") for m in ("SARIMA", *comparators)}
        for comp in comparators:
            diff = per["SARIMA"] - per[comp].reindex(per["SARIMA"].index)
            if diff.isna().any() or len(per[comp]) != len(per["SARIMA"]):
                raise ValueError(f"{window}: {comp} and SARIMA do not cover the same stations")
            test = {
                "window": window,
                "role": WINDOW_ROLES.get(window, ""),
                "comparison": f"SARIMA vs {comp}",
                "station_level": paired_wilcoxon(diff.to_numpy(), method="exact"),
            }
            if comp == POOLED:  # the sign test, for reference, on the pooled comparison only
                s = test["station_level"]
                test["sign_test_p_value"] = sign_test_p(s["sarima_better"], s["comparator_better"])
            tests.append(test)
    return tests


def check_pooled_forecasts(pooled: pd.DataFrame, window_frame: pd.DataFrame, pooled_json: dict) -> None:
    """docs/pooled_forecasts.csv reproduces docs/pooled_baseline.json: in every window, 300 rows
    over 50 stations, the same actuals as docs/window_forecasts.csv, the published pooled WAPE, and
    the published number of stations where SARIMA beats it. Raises SystemExit on a mismatch."""
    key = ["window", "station", "month"]
    if set(pooled["model"]) != {POOLED}:
        raise SystemExit(f"{POOLED_FORECASTS}: model column must be '{POOLED}' only")
    sarima = window_frame[window_frame["model"] == "SARIMA"]
    both = pooled.merge(sarima[key + ["actual", "forecast"]], on=key, how="inner",
                        validate="one_to_one", suffixes=("", "_sarima"))
    if len(both) != len(pooled) or not (both["actual"] == both["actual_sarima"]).all():
        raise SystemExit(f"{POOLED_FORECASTS}: rows or actuals differ from {WINDOW_FORECASTS}")
    for o in pooled_json["by_origin"]:
        g = both[both["window"] == o["window"]].rename(columns={"station": "station_id"})
        if len(g) != 300 or g["station_id"].nunique() != 50:
            raise SystemExit(f"{POOLED_FORECASTS} {o['window']}: expected 300 rows over 50 stations, got {len(g)}")
        got = round(wape(g["actual"], g["forecast"]), 2)
        if got != o["pooled_wape_pct"]:
            raise SystemExit(f"{POOLED_FORECASTS} {o['window']}: WAPE {got} does not match {POOLED_JSON}")
        beats = int((station_wape(g, "forecast_sarima") < station_wape(g, "forecast")).sum())
        if beats != o["stations_sarima_beats_pooled"]:
            raise SystemExit(f"{POOLED_FORECASTS} {o['window']}: SARIMA beats pooled at {beats} stations, "
                             f"not as {POOLED_JSON} says")


def check_window_forecasts(frame: pd.DataFrame, published: dict) -> None:
    """The saved forecasts reproduce backtest_windows.json: WAPE of SARIMA, Prophet and seasonal
    naive in every window, and SARIMA's station wins against Prophet and seasonal naive.
    Raises SystemExit on a mismatch."""
    for window in frame["window"].unique():
        g = frame[frame["window"] == window].rename(columns={"station": "station_id"})
        per = {}
        for model in ("SARIMA", "Prophet", "SeasonalNaive"):
            m = g[g["model"] == model]
            got = round(wape(m["actual"], m["forecast"]), 2)
            if got != published[(window, model)]["wape"]:
                raise SystemExit(f"{WINDOW_FORECASTS} {window} {model}: WAPE {got} does not match backtest_windows.json")
            per[model] = station_wape(m, "forecast")
        for comp in ("Prophet", "SeasonalNaive"):
            wins = int((per["SARIMA"] < per[comp]).sum())
            if wins != published[(window, comp)]["stations_sarima_beats"]:
                raise SystemExit(f"{WINDOW_FORECASTS} {window}: SARIMA beats {comp} at {wins} stations, "
                                 f"not as backtest_windows.json says")


def _load(name: str):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def build() -> dict:
    actuals = pd.DataFrame(_load("ridership_actuals.json"))[["station_id", "month", "ridership"]]
    backtest = _load("backtest_windows.json")
    published = {(r["window"], r["model"]): r for r in backtest["rows"]}

    # 1. Simple baselines at every origin.
    origins = []
    for w in backtest["windows"]:
        origin = w["fit_through"][:7]
        rows = baseline_rows(actuals, origin, months_between(w["first_month"], w["last_month"]))
        persistence = round(wape(rows["actual"], rows["Persistence"]), 2)
        seasonal = round(wape(rows["actual"], rows["SeasonalNaive"]), 2)
        if seasonal != published[(w["id"], "SeasonalNaive")]["wape"]:
            raise SystemExit(f"{w['id']}: seasonal naive {seasonal} does not match backtest_windows.json")
        origins.append({
            "window": w["id"],
            "origin": origin,
            "months": f"{w['first_month']} to {w['last_month']}",
            "n": int(len(rows)),
            "persistence_wape_pct": persistence,
            "seasonal_naive_wape_pct": seasonal,
            "better_simple_rule": "persistence" if persistence < seasonal else "seasonal naive",
            "sarima_wape_pct": published[(w["id"], "SARIMA")]["wape"],
        })

    # Test-window rows: the actual, persistence and every committed per-row forecast.
    tw = next(w for w in backtest["windows"] if w["id"] == TEST_WINDOW)
    rows = baseline_rows(actuals, tw["fit_through"][:7], months_between(tw["first_month"], tw["last_month"]))
    rows = rows.drop(columns="SeasonalNaive")
    for model, fname in FORECAST_FILES.items():
        f = pd.DataFrame(_load(fname))[["station_id", "month", "p50"]].rename(columns={"p50": model})
        rows = rows.merge(f, on=["station_id", "month"], how="inner", validate="one_to_one")
    if len(rows) != 300:
        raise SystemExit(f"expected 300 test-window rows, got {len(rows)}")
    for model in FORECAST_FILES:
        got = round(wape(rows["actual"], rows[model]), 2)
        if got != published[(TEST_WINDOW, model)]["wape"]:
            raise SystemExit(f"{model}: test WAPE {got} does not match backtest_windows.json")

    per_station = {m: station_wape(rows, m) for m in ("SARIMA", *COMPARATORS)}

    # 2. Stations won per window.
    wins = []
    for w in backtest["windows"]:
        beats = {short: published[(w["id"], long)]["stations_sarima_beats"] for short, long in BACKTEST_NAMES.items()}
        entry = {"window": w["id"], "stations": 50, "sarima_beats": beats}
        if w["id"] == TEST_WINDOW:
            for comp in ("Prophet", "SeasonalNaive"):
                computed = int((per_station["SARIMA"] < per_station[comp]).sum())
                if computed != beats[comp]:
                    raise SystemExit(f"{comp}: {computed} station wins does not match backtest_windows.json")
            beats["Persistence"] = int((per_station["SARIMA"] < per_station["Persistence"]).sum())
            entry["source"] = ("computed from forecasts_*.json and ridership_actuals.json (Prophet and "
                               "SeasonalNaive agree with backtest_windows.json); Chronos1_ZeroShot from "
                               "backtest_windows.json")
        else:
            entry["source"] = ("backtest_windows.json (stations_sarima_beats); the Prophet and SeasonalNaive "
                               "counts agree with docs/window_forecasts.csv")
        wins.append(entry)

    # 3. Paired tests on the test window.
    tests = []
    for comp in COMPARATORS:
        station_diff = per_station["SARIMA"] - per_station[comp]
        row_diff = (rows["SARIMA"] - rows["actual"]).abs() - (rows[comp] - rows["actual"]).abs()
        tests.append({
            "window": TEST_WINDOW,
            "comparison": f"SARIMA vs {comp}",
            "station_level": paired_wilcoxon(station_diff.to_numpy(), method="exact"),
            "row_level": paired_wilcoxon(row_diff.to_numpy(), method="approx"),
        })

    # 4. The station-level test on every window, from the saved per-station-month forecasts.
    window_frame = pd.read_csv(WINDOW_FORECASTS, dtype={"station": str})
    check_window_forecasts(window_frame, published)
    pooled_frame = pd.read_csv(POOLED_FORECASTS, dtype={"station": str})
    check_pooled_forecasts(pooled_frame, window_frame, json.loads(POOLED_JSON.read_text(encoding="utf-8")))
    window_frame = pd.concat([window_frame, pooled_frame], ignore_index=True)
    window_ids = [w["id"] for w in backtest["windows"]]
    tests_by_window = window_station_tests(window_frame, window_ids, (*WINDOW_COMPARATORS, POOLED))
    # On the test window the file must give the same station counts as the tests above.
    for t in tests_by_window:
        same = next((x for x in tests if x["window"] == t["window"] and x["comparison"] == t["comparison"]), None)
        if same and same["station_level"]["sarima_better"] != t["station_level"]["sarima_better"]:
            raise SystemExit(f"{t['window']} {t['comparison']}: {WINDOW_FORECASTS} and forecasts_*.json disagree")

    return {
        "generated_by": "scripts/significance.py",
        "command": COMMAND,
        "inputs": [f"website/data/{n}" for n in
                   ("ridership_actuals.json", "backtest_windows.json", *FORECAST_FILES.values())]
                  + [str(WINDOW_FORECASTS), str(POOLED_FORECASTS), str(POOLED_JSON)],
        "definitions": {
            "wape": "sum |forecast - actual| / sum actual * 100, pooled over the rows",
            "persistence": "every month of the window = the station's actual in the origin month (the last observed month)",
            "seasonal_naive": "every month = the station's actual 12 months earlier",
            "test": "Wilcoxon signed-rank, two-sided, zero_method='wilcox' (scipy.stats.wilcoxon)",
            "station_level": ("unit = station, n = 50: the difference in each station's own six-month WAPE, "
                              "SARIMA minus comparator; exact null distribution. This is the headline test."),
            "row_level": ("unit = station-month, n = 300: the difference in absolute error, SARIMA minus "
                          "comparator; normal approximation. The six months of a station are dependent, so "
                          "this p-value overstates the evidence."),
            "sarima_beats": "number of stations where SARIMA's six-month WAPE is lower than the comparator's",
            "tests_by_window": ("the station-level test (as station_level above) at each of the three origins, "
                                "from docs/window_forecasts.csv (written by scripts/window_forecasts.py, which "
                                "refits the models; this script only reads it) and, for the pooled regression, "
                                "docs/pooled_forecasts.csv (written by scripts/pooled_baseline.py)"),
            "sign_test_p_value": ("on the pooled comparison only, for reference: two-sided exact binomial test "
                                  "of sarima_better out of sarima_better + comparator_better stations against "
                                  "1/2 (scipy.stats.binomtest); it uses only who wins each station"),
        },
        "baselines_by_origin": origins,
        "wins_by_window": wins,
        "tests": tests,
        "tests_scope": ("'tests' covers the test window (Jul-Dec 2025) only, from website/data/forecasts_*.json, "
                        "at station and row level. 'tests_by_window' repeats the station-level test at all three "
                        "origins (Jul-Dec 2024, Jan-Jun 2025, Jul-Dec 2025) against Prophet, ETS, seasonal naive and the "
                        "pooled regression, from docs/window_forecasts.csv and docs/pooled_forecasts.csv; its "
                        "Jul-Dec 2025 counts agree with 'tests'."),
        "tests_by_window": tests_by_window,
        "caveats": CAVEATS,
    }


def main() -> int:
    result = build()
    OUT.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for o in result["baselines_by_origin"]:
        print(f"{o['window']} (origin {o['origin']}): persistence {o['persistence_wape_pct']:.2f}%, "
              f"seasonal naive {o['seasonal_naive_wape_pct']:.2f}%, SARIMA {o['sarima_wape_pct']:.2f}%")
    for t in result["tests"]:
        s, r = t["station_level"], t["row_level"]
        print(f"{t['comparison']}: station level {s['sarima_better']}/{s['n']}, p = {s['p_value']:.3g}; "
              f"row level {r['sarima_better']}/{r['n']}, p = {r['p_value']:.3g}")
    for t in result["tests_by_window"]:
        s = t["station_level"]
        sign = f", sign test p = {t['sign_test_p_value']:.3g}" if "sign_test_p_value" in t else ""
        print(f"{t['window']} {t['comparison']}: station level {s['sarima_better']}/{s['n']}, p = {s['p_value']:.3g}{sign}")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
