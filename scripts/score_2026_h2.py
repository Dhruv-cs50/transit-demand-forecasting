#!/usr/bin/env python3
"""Three more out-of-sample checks on BART's 2026 ridership, all with unchanged settings.

SCORED AFTER THE DATA ARRIVED (Dec 9); NOT FROZEN IN ADVANCE; SETTINGS UNCHANGED FROM THE DEC
2025 CONFIGURATION. The Jul-Nov 2026 actuals (data/actuals_2026.csv) were already in the
repository when this script was written, so none of this is a frozen test. Only the Jan-Jun 2026
SARIMA forecast was frozen in advance (scripts/freeze_forecast.py). What keeps these checks
honest is that nothing is chosen here: every model runs with the settings it already had (the
SARIMA order, the ridge lambda and ETS form chosen on 2024-H2, configs/model.yaml for Prophet and
for the band factor k = 0.75), through the same functions as scripts/score_2026_alternatives.py.

1. Jul-Nov 2026 from a June 2026 origin  ->  docs/score_2026_h2.json
   Every method is refit on data through 2026-06: the committed store (2022-01 to 2025-12) plus
   BART's Jan-Jun 2026 rows, read by score_frozen_2026.load_actuals. Jul-Nov 2026 is given to the
   models only as blank rows (station and month, ridership empty), as score_2026_alternatives does
   for Jan-Jun; the real Jul-Nov numbers are read separately and only used for scoring.
   Five months, 250 station-months: BART had published Jul-Nov on Dec 9, not December, so the
   window is five months where the config's horizon is six (horizon_steps=5 for SARIMA and
   Prophet; pooled and ETS forecast only the months asked for).

       SARIMA         models/baselines/arima.run_arima_all_stations, order (0,1,1)(0,1,1,12)
       Pooled         scripts/pooled_baseline.forecast_window, ridge lambda 1
       ETS            scripts/ets_baseline.forecast_window, "trend=add, seasonal=add"
       Prophet        models/baselines/prophet_baseline.run_prophet_all_stations
       SeasonalNaive  benchmarks.seasonal_naive_forecast (each month = the same month of 2025)
       Persistence    scripts/window_forecasts.persistence_forecast (June 2026 carried forward)
       Ensemble       (SARIMA + Pooled) / 2, scripts/ensemble_check.average_forecasts

   Reported per method: WAPE, bias, WAPE by month, and the stations where SARIMA's own five-month
   WAPE is lower, with the exact two-sided Wilcoxon test (score_2026_alternatives.method_result,
   which is scripts/significance.py's test). For SARIMA also its P10-P90 coverage, raw and with
   the width factor k from configs/model.yaml (not refit), and its per-station WAPE.

2. Persistence on Jan-Jun 2026  ->  docs/persistence_2026h1.json
   Dec 2025 carried forward, scored against the frozen SARIMA forecast exactly as
   score_2026_alternatives scores the other methods. docs/alternatives_2026_score.json is not
   touched.

3. The growth flag at the Dec 2025 origin  ->  docs/growth_flag_2026.json
   scripts/growth_flag_check.py's rule, unchanged, computed from data through Dec 2025 only, and
   the flagged stations' rank among the 50 by the frozen forecast's Jan-Jun 2026 WAPE
   (docs/frozen_2026_score.json). docs/growth_flag_check.json (the June 2025 origin) is not
   touched.

Checks before anything is written (the run stops if one fails):
  * the frozen SARIMA file matches its pinned sha256, and the committed store matches the hash in
    docs/frozen_2026_score.json;
  * the SARIMA refit code, run at the Dec 2025 origin, reproduces the frozen Jan-Jun 2026 P10, P50
    and P90 within 1 trip (the tolerance scripts/reproduce_all.sh allows SARIMA refits; on the
    machine that froze it the difference is under 0.01, the file's rounding), so the June 2026
    refit is the same model as the frozen one;
  * the 2026 CSV has the store's 50 stations in every month, and each month's system total is
    within 0.9x-1.4x the same month of 2025 (a units mistake, such as daily averages, would be
    about 22x off);
  * every model's training rows end at the origin and the months it forecasts are blank;
  * every method has a forecast for every scored station-month (250 in Jul-Nov, 300 in Jan-Jun);
  * the frozen SARIMA WAPE on Jan-Jun 2026 equals docs/frozen_2026_score.json (4.21%).

Run from the repository root (about 30 seconds, most of it Prophet):
    uv run python scripts/score_2026_h2.py
Reruns write the same bytes: keys sorted, numbers rounded, nothing time-stamped.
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


alt = _load("score_2026_alternatives")   # method_result, as_rows, blank rows, fixed settings
sf = alt.sf                               # score_frozen_2026: actuals, hash checks, score_table
sig = alt.sig                             # significance: wape, station_wape, CAVEATS
ens = alt.ens                             # ensemble_check: average_forecasts
wf = _load("window_forecasts")            # persistence_forecast
bs = _load("band_scaling")                # band_stats (coverage at a width factor k)
gf = _load("growth_flag_check")           # growth_change, flag_stations

DOCS = REPO / "docs"
OUT_H2 = "score_2026_h2.json"
OUT_PERSISTENCE = "persistence_2026h1.json"
OUT_GROWTH = "growth_flag_2026.json"
ALTERNATIVES_JSON = DOCS / "alternatives_2026_score.json"
COMMAND = "uv run python scripts/score_2026_h2.py"

LABEL = ("scored after the data arrived (Dec 9); not frozen in advance; settings unchanged from the "
         "Dec 2025 configuration")

H1_MONTHS = sf.MONTHS                                    # 2026-01 .. 2026-06
H2_MONTHS = [f"2026-{m:02d}" for m in range(7, 12)]      # 2026-07 .. 2026-11
WINDOW_H2 = {"id": "2026-H2", "fit_through": "2026-06-30", "first_month": "2026-07", "last_month": "2026-11"}
METHODS_H2 = ["Pooled", "ETS", "Prophet", "SeasonalNaive", "Persistence", "Ensemble"]

GROWTH_ORIGIN = pd.Timestamp("2025-12-01")   # the frozen forecast's origin
REFIT_TOLERANCE = 1.0                        # trips, as reproduce_all.sh allows SARIMA refits
SCALE_RANGE = (0.9, 1.4)                     # 2026 month total / same month of 2025
N_STATIONS = 50
WORST_N = 5

log = logging.getLogger("score_2026_h2")


def _r(x: float, nd: int = 2) -> float:
    return round(float(x), nd)


def render(report: dict) -> str:
    return json.dumps(report, indent=2, sort_keys=True) + "\n"


# ── Data ───────────────────────────────────────────────────────────────────────

def check_scale(committed: pd.DataFrame, actuals: pd.DataFrame) -> dict[str, float]:
    """Each 2026 month: the store's 50 stations, and a system total within SCALE_RANGE of the same
    month of 2025. Returns {month: ratio}. Raises SystemExit."""
    stations = sorted(committed["station_id"].astype(str).unique())
    last_year = committed.groupby(committed["timestamp"].dt.strftime("%Y-%m"))["ridership"].sum()
    ratios = {}
    for month, g in actuals.groupby(actuals["period"].dt.strftime("%Y-%m")):
        if sorted(g["station_id"].astype(str)) != stations:
            raise SystemExit(f"{month}: the 2026 stations are not the store's {len(stations)} stations")
        ratio = float(g["ridership"].sum() / last_year[f"2025{month[4:]}"])
        if not SCALE_RANGE[0] <= ratio <= SCALE_RANGE[1]:
            raise SystemExit(f"{month}: system total is {ratio:.3f}x the same month of 2025, outside "
                             f"{SCALE_RANGE}; check the CSV's units")
        ratios[month] = round(ratio, 3)
    return ratios


def h2_input(committed: pd.DataFrame, h1: pd.DataFrame, h2: pd.DataFrame) -> pd.DataFrame:
    """The committed store, the Jan-Jun 2026 rows with their ridership, and blank Jul-Nov rows."""
    if committed["timestamp"].max() != pd.Timestamp("2025-12-01"):
        raise SystemExit("The committed store must end at Dec 2025")
    return pd.concat([committed, h1, alt.blank_2026_rows(h2)], ignore_index=True)


# ── Story 1: Jul-Nov 2026 from a June 2026 origin ──────────────────────────────

def sarima(df: pd.DataFrame, cfg: dict, fit_through: str, horizon: int) -> pd.DataFrame:
    """run_arima_all_stations with the arguments scripts/window_forecasts.py passes."""
    from models.baselines.arima import run_arima_all_stations
    with tempfile.TemporaryDirectory() as tmp:
        return run_arima_all_stations(df, cfg, output_dir=Path(tmp), train_cutoff=pd.Timestamp(fit_through),
                                      horizon_steps=horizon, freq="MS")


def check_sarima_refit(committed: pd.DataFrame, cfg: dict, payload: dict) -> float:
    """The refit code at the Dec 2025 origin must give the frozen file's P10/P50/P90 (within
    REFIT_TOLERANCE trips). Returns the largest difference. Raises SystemExit."""
    preds = sarima(committed, cfg, alt.WINDOW["fit_through"], len(H1_MONTHS))
    if len(preds) != N_STATIONS * len(H1_MONTHS):
        raise SystemExit(f"SARIMA refit at Dec 2025 gave {len(preds)} rows, expected 300")
    worst = 0.0
    for r in preds.itertuples():
        q = payload["forecasts"][str(r.station_id)][r.timestamp.strftime("%Y-%m")]
        worst = max(worst, abs(r.p10 - q["p10"]), abs(r.p50 - q["p50"]), abs(r.p90 - q["p90"]))
    if worst > REFIT_TOLERANCE:
        raise SystemExit(f"SARIMA refit at Dec 2025 differs from the frozen file by {worst:.4f} trips")
    return worst


def forecast_h2(df: pd.DataFrame, cfg: dict, lam: float, ets_config: dict) -> tuple[dict, pd.DataFrame, dict]:
    """({method: rows}, SARIMA's own P10/P50/P90 rows, ETS fit notes) from the June 2026 origin."""
    train, test = window_frames(df, cfg, WINDOW_H2)
    if train["timestamp"].max() != pd.Timestamp("2026-06-01") or test["ridership"].notna().any():
        raise SystemExit("Training rows must end at Jun 2026, and the Jul-Nov rows must be blank")
    if len(test) != N_STATIONS * len(H2_MONTHS):
        raise SystemExit(f"{len(test)} Jul-Nov rows to forecast, expected 250")
    horizon = len(H2_MONTHS)
    out = {}
    out["SeasonalNaive"] = alt.as_rows(benchmarks.seasonal_naive_forecast(train, test, "MS"), "SeasonalNaive")
    out["Persistence"] = alt.as_rows(wf.persistence_forecast(train, test), "Persistence")
    p, _ = alt.pooled.forecast_window(df, cfg, WINDOW_H2, lam)
    out["Pooled"] = alt.as_rows(p, "Pooled")
    e, failures, conv = alt.ets.forecast_window(df, cfg, WINDOW_H2, ets_config)
    out["ETS"] = alt.as_rows(e, "ETS")
    s = sarima(df, cfg, WINDOW_H2["fit_through"], horizon)
    out["SARIMA"] = alt.as_rows(s, "SARIMA")
    from models.baselines.prophet_baseline import run_prophet_all_stations
    with tempfile.TemporaryDirectory() as tmp:
        pr = run_prophet_all_stations(df, cfg, output_dir=Path(tmp), train_cutoff=WINDOW_H2["fit_through"],
                                      horizon_steps=horizon, freq="MS")
    out["Prophet"] = alt.as_rows(pr, "Prophet")
    band = pd.DataFrame({"station_id": s["station_id"].astype(str).to_numpy(),
                         "month": pd.to_datetime(s["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                         "p10": s["p10"].to_numpy(dtype=float), "p50": s["p50"].to_numpy(dtype=float),
                         "p90": s["p90"].to_numpy(dtype=float)})
    notes = {"configuration": ets_config["name"], "fallback_stations": failures,
             "convergence_warning_stations": conv}
    return out, band, notes


def actual_rows(actuals: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({"station_id": actuals["station_id"].astype(str).to_numpy(),
                         "month": actuals["period"].dt.strftime("%Y-%m").to_numpy(),
                         "actual": actuals["ridership"].to_numpy(dtype=float)})


def h2_table(h2: pd.DataFrame, forecasts: dict) -> pd.DataFrame:
    """One row per Jul-Nov station-month: actual, every method, and the SARIMA-pooled average."""
    table = actual_rows(h2)
    for name, rows in forecasts.items():
        table = table.merge(rows, on=["station_id", "month"], how="left", validate="one_to_one")
    if table.isna().any().any() or len(table) != N_STATIONS * len(H2_MONTHS):
        raise SystemExit("Some Jul-Nov station-month has no forecast")
    both = ens.average_forecasts(
        table.assign(window=WINDOW_H2["id"], station=table["station_id"], forecast=table["SARIMA"]),
        table.assign(window=WINDOW_H2["id"], station=table["station_id"], forecast=table["Pooled"]))
    table = table.merge(both[["station_id", "month", "ensemble"]].rename(columns={"ensemble": "Ensemble"}),
                        on=["station_id", "month"], validate="one_to_one")
    return table.sort_values(["station_id", "month"]).reset_index(drop=True)


def band_rows(table: pd.DataFrame, band: pd.DataFrame) -> pd.DataFrame:
    """SARIMA's own band in band_scaling's layout (forecast, lower, upper, actual)."""
    m = table[["station_id", "month", "actual"]].merge(band, on=["station_id", "month"], validate="one_to_one")
    if len(m) != len(table) or m.isna().any().any():
        raise SystemExit("SARIMA's band is missing for some station-month")
    return pd.DataFrame({"station": m["station_id"], "month": m["month"], "forecast": m["p50"],
                         "lower": m["p10"], "upper": m["p90"], "actual": m["actual"]})


def coverage_entry(rows: pd.DataFrame, k: float) -> dict:
    stats = bs.band_stats(rows, k)
    by_month = {mo: _r(bs.band_stats(g, k)["coverage_pct"], 1) for mo, g in rows.groupby("month")}
    return {"k": k, "coverage_pct": _r(stats["coverage_pct"], 1), "coverage_pct_by_month": by_month,
            "mean_width_pct_of_forecast": _r(stats["mean_width_pct_of_forecast"])}


def per_station(table: pd.DataFrame) -> dict:
    from machine_learning_files.bart_stations import CODE_TO_NAME
    w = sig.station_wape(table, "SARIMA")
    return {s: {"station_name": CODE_TO_NAME.get(s, s), "sarima_wape_pct": _r(v)} for s, v in w.items()}


def worst_stations(stations: dict, n: int = WORST_N) -> list[dict]:
    """The n largest WAPEs; ties broken by station id so the order never changes."""
    order = sorted(stations, key=lambda s: (-stations[s]["sarima_wape_pct"], s))[:n]
    return [{"station_id": s, **stations[s]} for s in order]


def h2_report(table: pd.DataFrame, band: pd.DataFrame, ets_notes: dict, lam: float, k: float,
              scale: dict) -> dict:
    rows = band_rows(table, band)
    stations = per_station(table)
    return {
        "label": LABEL,
        "generated_by": "scripts/score_2026_h2.py",
        "command": COMMAND,
        "window": {**WINDOW_H2, "months": H2_MONTHS, "n_rows": int(len(table)),
                   "stations": int(table["station_id"].nunique()),
                   "data_used": ("the committed feature store (2022-01, data.train_start, to 2025-12) plus "
                                 "BART's Jan-Jun 2026 rows (data/actuals_2026.csv); Jul-Nov 2026 given to "
                                 "the models as blank rows"),
                   "why_five_months": ("BART had published Jul-Nov 2026 by Dec 9; the config's horizon is six "
                                       "months, so SARIMA and Prophet were asked for five steps and pooled and "
                                       "ETS for the five scored months")},
        "methods": {
            "SARIMA": ("refit from the June 2026 origin: models/baselines/arima.py run_arima_all_stations, "
                       "order (0,1,1)(0,1,1,12), unchanged; the same code reproduces the frozen Jan-Jun "
                       f"2026 forecast from the Dec 2025 origin (within {REFIT_TOLERANCE:g} trip)"),
            "Pooled": f"scripts/pooled_baseline.py forecast_window, ridge lambda {lam:g} (chosen on 2024-H2)",
            "ETS": f"scripts/ets_baseline.py forecast_window, {ets_notes['configuration']} (chosen on 2024-H2)",
            "Prophet": "models/baselines/prophet_baseline.py run_prophet_all_stations, configs/model.yaml settings",
            "SeasonalNaive": "models/baselines/benchmarks.py seasonal_naive_forecast: the same month of 2025",
            "Persistence": "scripts/window_forecasts.py persistence_forecast: June 2026 carried forward",
            "Ensemble": "(SARIMA P50 + Pooled) / 2, scripts/ensemble_check.py average_forecasts",
        },
        "definitions": {
            "wape_pct": "sum |max(P50, 0) - actual| / sum actual * 100 over the 250 station-months",
            "bias_pct": "sum(P50 - actual) / sum(actual) * 100; positive means over-forecast",
            "stations_sarima_beats": "stations (of 50) where SARIMA's own five-month WAPE is lower than this method's",
            "wilcoxon_sarima_vs_this": ("two-sided Wilcoxon signed-rank, exact null, one pair per station: "
                                        "SARIMA's five-month WAPE minus this method's (scripts/significance.py "
                                        "paired_wilcoxon); negative differences mean SARIMA is better"),
        },
        "results": {m: alt.method_result(table, m) for m in ["SARIMA", *METHODS_H2]},
        "sarima_band": {
            "raw": coverage_entry(rows, 1.0),
            "width_factor": coverage_entry(rows, k),
            "note": (f"k = {k:g} is configs/model.yaml interval_scale.SARIMA.k, fitted on the six-month "
                     "2024-H2 to 2025-H2 backtests and not refit here; these are horizons 1-5 only. "
                     "Nominal coverage of a P10-P90 band is 80%."),
        },
        "sarima_by_station": stations,
        "sarima_worst_5_stations": worst_stations(stations),
        "ets_fit": ets_notes,
        "actuals": ("data/actuals_2026.csv (written from BART's workbooks and checked against their Grand "
                    "Total row when it was written); Jan-Jun read by score_frozen_2026.load_actuals"),
        "system_total_vs_same_month_2025": scale,
        "checks": [
            "frozen SARIMA file matches its pinned sha256",
            "committed feature store matches committed_store_sha256 in docs/frozen_2026_score.json",
            f"the SARIMA refit code at the Dec 2025 origin reproduces the frozen P10/P50/P90 within {REFIT_TOLERANCE} trips",
            f"every 2026 month has the store's 50 stations and a system total {SCALE_RANGE[0]}-{SCALE_RANGE[1]}x the same month of 2025",
            "the models were given training rows ending Jun 2026 and blank Jul-Nov rows",
            "every method has a forecast for all 250 station-months",
        ],
        "caveats": [
            LABEL,
            ("The Jul-Nov 2026 actuals were in the repository before this script was written, so this is "
             "not a frozen test; no setting was chosen on these months."),
            "One five-month window. Its p-values say nothing about other windows.",
            sig.CAVEATS[0],
            ("Six tests (SARIMA against each of six methods) with no multiple-comparison correction; a "
             "Bonferroni reading would require p < 0.05 / 6 = 0.0083."),
        ],
    }


# ── Story 2: persistence on Jan-Jun 2026 ───────────────────────────────────────

def persistence_table(committed: pd.DataFrame, h1: pd.DataFrame, cfg: dict, payload: dict) -> pd.DataFrame:
    """One row per Jan-Jun station-month: actual, frozen SARIMA P50 and persistence (Dec 2025)."""
    df = alt.forecast_input(committed, h1)
    train, test = window_frames(df, cfg, alt.WINDOW)
    if train["timestamp"].max() != pd.Timestamp("2025-12-01") or test["ridership"].notna().any():
        raise SystemExit("Training rows must end at Dec 2025, and the 2026 rows must be blank")
    persistence = alt.as_rows(wf.persistence_forecast(train, test), "Persistence")
    history = committed[committed["period"] <= pd.Timestamp("2025-12-01")]
    table = sf.score_table(payload, h1, history).rename(columns={"p50": "SARIMA"})
    table = table[["station_id", "month", "actual", "SARIMA"]].merge(
        persistence, on=["station_id", "month"], how="left", validate="one_to_one")
    if table.isna().any().any() or len(table) != N_STATIONS * len(H1_MONTHS):
        raise SystemExit("Some Jan-Jun station-month has no persistence forecast")
    return table


def persistence_report(table: pd.DataFrame, frozen_score: dict, alternatives: dict) -> dict:
    sarima = alt.method_result(table, "SARIMA")
    if sarima["wape_pct"] != frozen_score["overall"]["sarima_wape_pct"]:
        raise SystemExit(f"Frozen SARIMA WAPE {sarima['wape_pct']} vs docs/frozen_2026_score.json")
    return {
        "label": LABEL,
        "generated_by": "scripts/score_2026_h2.py",
        "command": COMMAND,
        "window": {**alt.WINDOW, "months": H1_MONTHS, "n_rows": int(len(table)),
                   "stations": int(table["station_id"].nunique())},
        "methods": {
            "SARIMA": "the frozen forecast forecasts/frozen/bart_2026H1_sarima.json (not refit)",
            "Persistence": "scripts/window_forecasts.py persistence_forecast: December 2025 carried forward",
        },
        "results": {"SARIMA": sarima, "Persistence": alt.method_result(table, "Persistence")},
        "other_methods_wape_pct_for_context": {
            m: r["wape_pct"] for m, r in alternatives["results"].items()},
        "context_source": "docs/alternatives_2026_score.json (not changed by this script)",
        "definitions": {
            "wape_pct": "sum |max(P50, 0) - actual| / sum actual * 100 over the 300 station-months",
            "bias_pct": "sum(P50 - actual) / sum(actual) * 100; positive means over-forecast",
            "wilcoxon_sarima_vs_this": ("two-sided Wilcoxon signed-rank, exact null, one pair per station "
                                        "(scripts/significance.py paired_wilcoxon); negative = SARIMA better"),
        },
        "checks": ["frozen SARIMA WAPE equals docs/frozen_2026_score.json",
                   "persistence was given training rows ending Dec 2025 and blank 2026 rows"],
        "caveats": [LABEL, sig.CAVEATS[0],
                    ("December 2025 (4.40 million trips) is below every Jan-Jun 2026 month (4.54-5.54 "
                     "million): 2026 ran 11-20% above 2025, and March-June are busier than December in "
                     "2025 too, so carrying December forward under-forecasts.")],
    }


# ── Story 3: the growth flag at the Dec 2025 origin ────────────────────────────

def growth_report(committed: pd.DataFrame, frozen_score: dict) -> dict:
    table = gf.growth_change(committed, GROWTH_ORIGIN)
    table = table.join(gf.flag_stations(table["change_pp"]))
    flagged = sorted(table.index[table["flagged"]])
    wape = pd.Series({s: v["sarima_wape_pct"] for s, v in frozen_score["by_station"].items()})
    if sorted(wape.index) != sorted(table.index):
        raise SystemExit("docs/frozen_2026_score.json and the store have different stations")
    rank = wape.rank(ascending=False, method="min").astype(int)          # 1 = worst of 50
    z_rank = table["z"].abs().rank(ascending=False, method="min").astype(int)
    worst = sorted(wape.index, key=lambda s: (-wape[s], s))[:WORST_N]

    def entry(s: str) -> dict:
        return {"change_pp": _r(table.loc[s, "change_pp"]), "z": _r(table.loc[s, "z"]),
                "flagged": bool(table.loc[s, "flagged"]), "rank_by_abs_z_of_50": int(z_rank[s]),
                "h1_2026_sarima_wape_pct": _r(wape[s]), "h1_2026_wape_rank_of_50": int(rank[s])}

    return {
        "label": ("applied on Dec 9, after the Jan-Jun 2026 errors were known; the rule is "
                  "scripts/growth_flag_check.py's, unchanged, and uses data through Dec 2025 only"),
        "generated_by": "scripts/score_2026_h2.py",
        "command": COMMAND,
        "rule": (f"scripts/growth_flag_check.py growth_change and flag_stations: change = mean YoY growth "
                 f"over the {gf.RECENT_MONTHS} months ending the origin (Oct-Dec 2025) minus mean YoY growth "
                 f"over the {gf.PRIOR_MONTHS} months before (Oct 2024 - Sep 2025), in percentage points; "
                 f"flag when |change - mean change| > {gf.N_SD:g} SD across the 50 stations"),
        "origin": f"{GROWTH_ORIGIN:%Y-%m}",
        "mean_change_pp": _r(table["change_pp"].mean(), 3),
        "sd_change_pp": _r(table["change_pp"].std(ddof=1), 3),
        "flagged": {s: entry(s) for s in flagged},
        "h1_2026_worst_5": [{"station_id": s, **entry(s)} for s in worst],
        "worst_5_caught_by_flag": [s for s in worst if s in flagged],
        "error_source": "per-station SARIMA WAPE of the frozen forecast, docs/frozen_2026_score.json by_station",
        "stations": {s: entry(s) for s in sorted(table.index)},
    }


# ── Main ───────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--workbooks", type=Path, default=sf.WORKBOOKS)
    parser.add_argument("--actuals-csv", type=Path, default=sf.ACTUALS_CSV)
    parser.add_argument("--out-dir", type=Path, default=DOCS)
    args = parser.parse_args(argv)

    sf.check_frozen_hash()
    frozen_score = json.loads(alt.FROZEN_SCORE.read_text(encoding="utf-8"))
    if sf.sha256(sf.COMMITTED_STORE) != frozen_score["committed_store_sha256"]:
        raise SystemExit("The committed store is not the one docs/frozen_2026_score.json was scored with")
    payload = json.loads(sf.ff.OUT_JSON.read_text())

    h1, _, _ = sf.load_actuals(args.workbooks, args.actuals_csv)
    h2 = sf.actuals_from_csv(args.actuals_csv, H2_MONTHS)
    for part in (h1, h2):
        sf.check_stations(part, list(payload["forecasts"]))

    committed = pd.read_parquet(sf.COMMITTED_STORE)
    committed["timestamp"] = pd.to_datetime(committed["timestamp"])
    scale = check_scale(committed, pd.concat([h1, h2], ignore_index=True))
    cfg = benchmarks.load_config()
    lam, ets_config = alt.fixed_settings()
    k = float(cfg["interval_scale"]["SARIMA"]["k"])

    refit_diff = check_sarima_refit(committed, cfg, payload)
    forecasts, band, ets_notes = forecast_h2(h2_input(committed, h1, h2), cfg, lam, ets_config)
    h2_rep = h2_report(h2_table(h2, forecasts), band, ets_notes, lam, k, scale)

    alternatives = json.loads(ALTERNATIVES_JSON.read_text(encoding="utf-8"))
    p_rep = persistence_report(persistence_table(committed, h1, cfg, payload), frozen_score, alternatives)
    g_rep = growth_report(committed, frozen_score)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, rep in ((OUT_H2, h2_rep), (OUT_PERSISTENCE, p_rep), (OUT_GROWTH, g_rep)):
        (args.out_dir / name).write_text(render(rep), encoding="utf-8")

    print(LABEL)
    print(f"SARIMA refit at Dec 2025 vs the frozen file: largest difference {refit_diff:.4f} trips")
    print("Jul-Nov 2026, June 2026 origin, 250 station-months:")
    for m, r in h2_rep["results"].items():
        extra = "" if m == "SARIMA" else (f"; SARIMA better at {r['stations_sarima_beats']}/50, "
                                          f"p = {r['wilcoxon_sarima_vs_this']['p_value']:.3g}")
        print(f"  {m:14s} WAPE {r['wape_pct']:5.2f}%  bias {r['bias_pct']:+6.2f}%{extra}")
    b = h2_rep["sarima_band"]
    print(f"  SARIMA P10-P90 coverage: raw {b['raw']['coverage_pct']}%, k = {k:g} {b['width_factor']['coverage_pct']}%")
    print("  SARIMA worst 5: " + ", ".join(f"{w['station_id']} {w['sarima_wape_pct']}%"
                                           for w in h2_rep["sarima_worst_5_stations"]))
    pr = p_rep["results"]["Persistence"]
    print(f"Jan-Jun 2026 persistence: WAPE {pr['wape_pct']}%, SARIMA better at {pr['stations_sarima_beats']}/50, "
          f"p = {pr['wilcoxon_sarima_vs_this']['p_value']:.3g}")
    print("Growth flag at Dec 2025: " + (", ".join(
        f"{s} (2026 H1 rank {v['h1_2026_wape_rank_of_50']} of 50)" for s, v in g_rep["flagged"].items()) or "none"))
    print(f"Wrote {OUT_H2}, {OUT_PERSISTENCE}, {OUT_GROWTH} to {args.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
