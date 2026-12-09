#!/usr/bin/env python3
"""Does SARIMA miss March and June 2026 because those months had one more weekday than a year before?

AFTER THE FACT. This test was designed and run on Dec 9, 2026, after the March and June 2026 misses
had been seen (docs/frozen_2026_score.json). It changes nothing that is deployed or published: the
API, the frozen forecast and every published number stay as they are.

The question. SARIMA forecasts each station's monthly total from earlier monthly totals. It cannot
see that one month has more working days than the same month a year earlier. March and June 2026
each had one more working weekday than March and June 2025, and those were SARIMA's two worst months
(about 6.7% too low). If the missing weekday is the reason, forecasting trips PER WEEKDAY and
multiplying back should remove most of that miss.

The test, as simple as it can be:
  1. Working weekdays per month = Monday-Friday days minus US federal holidays that fall on a
     weekday (pandas USFederalHolidayCalendar, the holiday list the repo already uses in
     Processing/feature_engineering.py and models/baselines/prophet_baseline.py; observed dates).
  2. Divide each station-month's trips by its month's weekday count.
  3. Fit the SAME SARIMA (0,1,1)(0,1,1,12) on that series, with the same function, training start
     and origins as the published windows (models/baselines/arima.run_arima_all_stations, called
     with the arguments scripts/window_forecasts.py uses).
  4. Multiply the forecast back by the target month's weekday count (and clip at 0, as the
     published WAPE does).
  5. Score WAPE on the three backtest windows (2024-H2, 2025-H1, 2025-H2) and on Jan-Jun 2026 from
     the Dec 2025 origin.

The wrapper (no new model code). run_arima_all_stations fits whatever is in the `ridership` column,
so the adjusted model is: a copy of the store with ridership divided by the weekday count, passed to
the unchanged function, and its P50 multiplied back. With a divisor of 1 the same wrapper is plain
SARIMA, and the run checks that it gives back the published WAPE in every window (so the wrapper
itself changes nothing).

"Before" (plain SARIMA) is the published forecast: docs/window_forecasts.csv for the three windows
and the frozen file forecasts/frozen/bart_2026H1_sarima.json for 2026 (sha256 checked).

For each window: WAPE before and after, the number of stations whose own WAPE went down, and an
exact two-sided Wilcoxon signed-rank test with one pair per station (adjusted minus plain station
WAPE; negative = the adjustment helped), done as scripts/significance.py does it (its functions are
reused).

Run from the repository root (about 20 seconds on a laptop):
    uv run python scripts/weekday_adjustment.py
The 2026 actuals come from score_frozen_2026.load_actuals: BART's six 2026 workbooks in
data/raw/bart/ if they are there (and data/actuals_2026.csv must then agree with them exactly),
otherwise data/actuals_2026.csv, which ships in the submission ZIP. Both give the same JSON.
Writes docs/weekday_adjustment.json. SARIMA refits can move single forecasts by about a trip; the
JSON holds 2-decimal WAPEs and station counts, which do not move.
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
from pandas.tseries.holiday import USFederalHolidayCalendar

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from models.baselines import benchmarks  # noqa: E402
from models.baselines.backtest_windows import WINDOWS, check_windows  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sig = _load("significance")          # wape, station_wape, paired_wilcoxon
sf = _load("score_frozen_2026")      # 2026 actuals, BART total check, frozen-file hash check

OUT = REPO / "docs" / "weekday_adjustment.json"
STORE = REPO / "data" / "processed" / "feature_store.parquet"
WINDOW_FORECASTS = REPO / "docs" / "window_forecasts.csv"
BACKTEST_JSON = REPO / "website" / "data" / "backtest_windows.json"
FROZEN_SCORE = REPO / "docs" / "frozen_2026_score.json"
COMMAND = "uv run python scripts/weekday_adjustment.py"
WINDOW_2026 = {"id": "2026-H1", "fit_through": "2025-12-31", "first_month": "2026-01", "last_month": "2026-06"}
LABEL = ("after the fact: designed and run on Dec 9, 2026, after the March and June 2026 misses were "
         "seen; nothing deployed or published was changed")

log = logging.getLogger("weekday_adjustment")


# ── Weekday counts ─────────────────────────────────────────────────────────────

def weekday_counts(first: str, last: str) -> dict[str, int]:
    """Working weekdays in each month 'YYYY-MM' from `first` to `last`: Monday-Friday days minus
    US federal holidays (observed dates) that fall on a weekday."""
    start = pd.Period(first, freq="M").start_time
    end = pd.Period(last, freq="M").end_time.normalize()
    holidays = set(USFederalHolidayCalendar().holidays(start=start, end=end))
    days = pd.date_range(start, end, freq="D")
    working = [d for d in days if d.weekday() < 5 and d not in holidays]
    counts = pd.Series(1, index=pd.DatetimeIndex(working)).groupby(lambda d: d.strftime("%Y-%m")).sum()
    return {m: int(counts.get(m, 0)) for m in sig.months_between(first, last)}


# ── The wrapper around the unchanged SARIMA ────────────────────────────────────

def sarima_forecast(df: pd.DataFrame, cfg: dict, window: dict, divisor: dict[str, int] | None,
                    scratch: Path) -> pd.DataFrame:
    """SARIMA P50 for one window, as station_id / month / forecast rows.

    divisor None: plain SARIMA. Otherwise ridership is divided by divisor[month] before the fit and
    the forecast multiplied by divisor[target month] after it. The fit itself is
    run_arima_all_stations with the arguments scripts/window_forecasts.py passes."""
    from models.baselines.arima import run_arima_all_stations

    data = df.copy()
    month = data["timestamp"].dt.strftime("%Y-%m")
    if divisor is not None:
        data["ridership"] = data["ridership"] / month.map(divisor).astype(float)
    freq = cfg["data"].get("resample_freq", "MS")
    horizon = cfg["data"].get("forecast_horizon_steps") or cfg["chronos2"].get("prediction_length_steps")
    fit = benchmarks.match_store_tz(df, pd.Timestamp(window["fit_through"]))
    # output_dir is a scratch folder: the default would overwrite the benchmark's published forecasts.
    preds = run_arima_all_stations(data, cfg, output_dir=scratch, train_cutoff=fit,
                                   horizon_steps=horizon, freq=freq)
    return back_transform(preds, divisor)


def back_transform(preds: pd.DataFrame, divisor: dict[str, int] | None) -> pd.DataFrame:
    """Rows station_id / month / forecast = max(P50 x divisor[month], 0); divisor None = x 1."""
    months = pd.to_datetime(preds["timestamp"]).dt.strftime("%Y-%m")
    scale = 1.0 if divisor is None else months.map(divisor).astype(float).to_numpy()
    return pd.DataFrame({"station_id": preds["station_id"].astype(str).to_numpy(),
                         "month": months.to_numpy(),
                         "forecast": np.maximum(preds["p50"].to_numpy(dtype=float) * scale, 0)})


# ── Scoring ────────────────────────────────────────────────────────────────────

def compare(rows: pd.DataFrame) -> dict:
    """rows: station_id, month, actual, plain, adjusted (300 rows over 50 stations).
    WAPE of each, by month, and the station-level comparison."""
    per_plain = sig.station_wape(rows, "plain")
    per_adj = sig.station_wape(rows, "adjusted")
    diff = (per_adj - per_plain.reindex(per_adj.index)).to_numpy()
    test = sig.paired_wilcoxon(diff, method="exact")
    by_month = {m: {"plain_wape_pct": round(sig.wape(g["actual"], g["plain"]), 2),
                    "adjusted_wape_pct": round(sig.wape(g["actual"], g["adjusted"]), 2)}
                for m, g in rows.groupby("month")}
    return {
        "n": int(len(rows)),
        "plain_wape_pct": round(sig.wape(rows["actual"], rows["plain"]), 2),
        "adjusted_wape_pct": round(sig.wape(rows["actual"], rows["adjusted"]), 2),
        "stations_improved": int((diff < 0).sum()),
        "stations_worse": int((diff > 0).sum()),
        "wilcoxon": {"n": test["n"], "statistic": test["statistic"], "p_value": test["p_value"],
                     "method": test["method"]},
        "by_month": by_month,
    }


def check_shape(rows: pd.DataFrame, what: str) -> None:
    """300 rows over 50 stations, no gaps: run_arima_all_stations skips a station whose fit fails."""
    if len(rows) != 300 or rows["station_id"].nunique() != 50 or rows.isna().any().any():
        raise SystemExit(f"{what}: expected 300 complete rows over 50 stations, got {len(rows)}")


def window_rows(saved: pd.DataFrame, window_id: str, adjusted: pd.DataFrame) -> pd.DataFrame:
    """The published SARIMA rows of one window joined to the adjusted forecasts."""
    s = saved[(saved["window"] == window_id) & (saved["model"] == "SARIMA")]
    plain = pd.DataFrame({"station_id": s["station"].astype(str).to_numpy(), "month": s["month"].to_numpy(),
                          "actual": s["actual"].to_numpy(dtype=float), "plain": s["forecast"].to_numpy(dtype=float)})
    rows = plain.merge(adjusted.rename(columns={"forecast": "adjusted"}), on=["station_id", "month"],
                       how="left", validate="one_to_one")
    check_shape(rows, window_id)
    return rows


def rows_2026(payload: dict, actuals: pd.DataFrame, adjusted: pd.DataFrame) -> pd.DataFrame:
    """Jan-Jun 2026: the actual, the frozen P50 (plain) and the adjusted forecast."""
    actual = actuals.set_index(["station_id", actuals["period"].dt.strftime("%Y-%m")])["ridership"]
    plain = pd.DataFrame([{"station_id": s, "month": m, "actual": float(actual[(s, m)]), "plain": float(q["p50"])}
                          for s, months in sorted(payload["forecasts"].items()) for m, q in sorted(months.items())])
    rows = plain.merge(adjusted.rename(columns={"forecast": "adjusted"}), on=["station_id", "month"],
                       how="left", validate="one_to_one")
    check_shape(rows, WINDOW_2026["id"])
    return rows


def reading(results: dict, counts: dict[str, int]) -> str:
    """One plain-language summary, written from the numbers."""
    y = results[WINDOW_2026["id"]]
    months = sig.months_between("2026-01", "2026-06")
    gained = [m for m in months if counts[m] > counts[sig.year_before(m)]]
    lost = [m for m in months if counts[m] < counts[sig.year_before(m)]]

    def fmt(ms):
        return ", ".join(f"{m} {y['by_month'][m]['plain_wape_pct']:.2f}% -> {y['by_month'][m]['adjusted_wape_pct']:.2f}%"
                         for m in ms)
    better = [w for w, r in results.items() if r["adjusted_wape_pct"] < r["plain_wape_pct"]]
    verdict = ("does not improve the model overall" if len(better) * 2 < len(results)
               else "improves the model in most windows")
    return (f"2026 months with more weekdays than a year before: {fmt(gained)}; with fewer: {fmt(lost)}. "
            f"Over Jan-Jun 2026 WAPE goes {y['plain_wape_pct']:.2f}% -> {y['adjusted_wape_pct']:.2f}% "
            f"({y['stations_improved']}/50 stations improved). The adjustment lowers WAPE in {len(better)} of "
            f"{len(results)} windows, so scaling the whole month by its weekday count {verdict}.")


# ── The run ────────────────────────────────────────────────────────────────────

def run(df: pd.DataFrame, cfg: dict, saved: pd.DataFrame, backtest: dict, frozen_score: dict,
        payload: dict, actuals: pd.DataFrame, forecaster=sarima_forecast) -> dict:
    """Every window and 2026. `forecaster` is sarima_forecast; tests pass a stand-in."""
    check_windows(WINDOWS, cfg)
    counts = weekday_counts("2019-01", WINDOW_2026["last_month"])
    published = {(r["window"], r["model"]): r["wape"] for r in backtest["rows"]}
    store = df[df["timestamp"] <= pd.Timestamp(WINDOW_2026["fit_through"])]
    results, wrapper_check = {}, {}
    with tempfile.TemporaryDirectory(prefix="weekday-adjustment-") as tmp:
        for w in [*WINDOWS, WINDOW_2026]:
            wid = w["id"]
            log.info("[%s] plain SARIMA through the wrapper", wid)
            plain_refit = forecaster(store, cfg, w, None, Path(tmp) / wid / "plain")
            log.info("[%s] SARIMA on trips per weekday", wid)
            adjusted = forecaster(store, cfg, w, counts, Path(tmp) / wid / "adjusted")
            if wid == WINDOW_2026["id"]:
                rows = rows_2026(payload, actuals, adjusted)
                want_plain = frozen_score["overall"]["sarima_wape_pct"]
            else:
                rows = window_rows(saved, wid, adjusted)
                want_plain = published[(wid, "SARIMA")]
            # The published WAPE comes back from the saved rows and from a plain refit through the wrapper.
            refit = rows[["station_id", "month", "actual"]].merge(plain_refit, on=["station_id", "month"],
                                                                  how="left", validate="one_to_one")
            check_shape(refit, f"{wid} plain refit")
            got_saved = round(sig.wape(rows["actual"], rows["plain"]), 2)
            got_refit = round(sig.wape(refit["actual"], refit["forecast"]), 2)
            if not (got_saved == got_refit == want_plain):
                raise SystemExit(f"{wid}: plain WAPE {got_saved} (saved) / {got_refit} (refit through the "
                                 f"wrapper) vs {want_plain} published")
            wrapper_check[wid] = got_refit
            results[wid] = compare(rows)
    for m, v in results[WINDOW_2026["id"]]["by_month"].items():
        if v["plain_wape_pct"] != frozen_score["by_month"][m]["sarima_wape_pct"]:
            raise SystemExit(f"{m}: frozen WAPE {v['plain_wape_pct']} vs docs/frozen_2026_score.json")

    shown = sig.months_between("2025-01", "2026-06")
    roles = {**sig.WINDOW_ROLES, "2026-H1": "frozen forecast's months (origin Dec 2025), scored in 2026"}
    return {
        "generated_by": "scripts/weekday_adjustment.py",
        "command": COMMAND,
        "label": LABEL,
        "question": ("Do March and June 2026 miss because those months had one more working weekday than a "
                     "year earlier, which a SARIMA on monthly totals cannot see?"),
        "method": [
            "weekdays = Monday-Friday days minus US federal holidays (pandas USFederalHolidayCalendar, observed "
            "dates; the list the repo already uses in Processing/feature_engineering.py)",
            "each station-month's trips divided by its month's weekdays",
            "the same SARIMA (0,1,1)(0,1,1,12), training start 2022-01 and origins as the published windows "
            "(models/baselines/arima.run_arima_all_stations, unchanged)",
            "forecast multiplied by the target month's weekdays, clipped at 0",
        ],
        "plain_is": ("the published SARIMA forecast: docs/window_forecasts.csv for 2024-H2, 2025-H1 and 2025-H2; "
                     "the frozen forecasts/frozen/bart_2026H1_sarima.json (sha256 checked) for 2026-H1"),
        "checks": [
            "plain SARIMA refit through the same wrapper (divisor 1) gives the published WAPE in every window "
            "and the frozen file's 4.21% on 2026-H1, so the wrapper itself changes nothing",
            "the 2026 actuals equal BART's Grand Total row (score_frozen_2026 check_against_bart_totals)",
            "every window has 300 rows over 50 stations for both forecasts",
        ],
        "definitions": {
            "wape_pct": "sum |forecast - actual| / sum actual * 100 over the station-months",
            "stations_improved": "stations whose own WAPE over the window is lower with the adjustment",
            "wilcoxon": ("two-sided Wilcoxon signed-rank, exact null, one pair per station: adjusted minus "
                         "plain station WAPE (scripts/significance.py paired_wilcoxon); negative = adjustment helped"),
        },
        "weekdays_by_month": {m: counts[m] for m in shown},
        "weekdays_2026_minus_2025": {m: counts[m] - counts[sig.year_before(m)]
                                     for m in sig.months_between("2026-01", "2026-06")},
        "plain_refit_wape_pct": wrapper_check,
        "reading": reading(results, counts),
        "windows": {wid: {"role": roles.get(wid, ""), **results[wid]} for wid in results},
        "caveats": [
            "After the fact: the question was asked because March and June 2026 missed. A test chosen after "
            "seeing the misses is weaker evidence than one fixed in advance.",
            "Trips per weekday also divides weekend trips by the weekday count, so it assumes weekend ridership "
            "moves with the number of weekdays; a month with an extra Saturday instead is not modelled.",
            ("The 50 stations share the same calendar, so a weekday effect hits them all at once; the Wilcoxon "
             "p-values assume independent stations and overstate the evidence."),
            "Four tests (three windows and 2026) with no multiple-comparison correction.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--workbooks", type=Path, default=sf.WORKBOOKS)
    parser.add_argument("--actuals-csv", type=Path, default=sf.ACTUALS_CSV,
                        help="read when the workbooks are absent (default data/actuals_2026.csv)")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    sf.check_frozen_hash()
    payload = json.loads(sf.ff.OUT_JSON.read_text())
    # The workbooks (checked against BART's Grand Total row and the CSV), or the CSV without them.
    actuals, _, _ = sf.load_actuals(args.workbooks, args.actuals_csv)
    sf.check_stations(actuals, list(payload["forecasts"]))

    df = pd.read_parquet(STORE)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    report = run(df, benchmarks.load_config(), pd.read_csv(WINDOW_FORECASTS, dtype={"station": str}),
                 json.loads(BACKTEST_JSON.read_text(encoding="utf-8")),
                 json.loads(FROZEN_SCORE.read_text(encoding="utf-8")), payload, actuals)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for wid, r in report["windows"].items():
        print(f"{wid}: plain {r['plain_wape_pct']:.2f}% -> adjusted {r['adjusted_wape_pct']:.2f}%, "
              f"{r['stations_improved']}/50 stations improved, Wilcoxon p = {r['wilcoxon']['p_value']:.3g}")
    for m in ("2026-03", "2026-06"):
        v = report["windows"]["2026-H1"]["by_month"][m]
        print(f"{m}: plain {v['plain_wape_pct']:.2f}% -> adjusted {v['adjusted_wape_pct']:.2f}%")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
