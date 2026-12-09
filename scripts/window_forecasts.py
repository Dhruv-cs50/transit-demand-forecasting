#!/usr/bin/env python3
"""Save every model's per-station-month forecasts at all three forecast origins.

website/data/forecasts_*.json hold per-row forecasts for the test window (Jul-Dec 2025) only, so the
station-level significance tests could only be run there. This script refits the models at all
three origins and saves one row per window, station, month and model, so scripts/significance.py
can run the same station-level test on every window.

    window    fit through   forecast
    2024-H2   2024-06-30    Jul-Dec 2024   (the tuning window)
    2025-H1   2024-12-31    Jan-Jun 2025
    2025-H2   2025-06-30    Jul-Dec 2025   (the published test window)

Models, all through the functions that produced the published numbers (no new model code):
    SARIMA, Prophet  run_arima_all_stations / run_prophet_all_stations, called with the same
                     arguments as models/baselines/backtest_windows.forecast_window
    SeasonalNaive    benchmarks.seasonal_naive_forecast (same month last year)
    Persistence      the station's actual in the origin month, carried forward
    ETS              scripts/ets_baseline.forecast_window, with the configuration chosen on the
                     tuning window (read from docs/ets_baseline.json, not chosen again here)
Training rows and scored rows come from backtest_windows.window_frames for every model.

Chronos-1 zero-shot is NOT included: it needs torch and the model weights and is slow, and none of
the significance tests compare against it. backtest_windows.py still scores it; its numbers are in
website/data/backtest_windows.json. This script also does not need the benchmark leaderboard, so it
runs from a fresh clone with the committed feature store.

Columns of the output (one row per window x station x month x model, 3 x 50 x 6 x 5 = 4,500 rows):
    window    2024-H2 / 2025-H1 / 2025-H2
    station   station_id
    month     YYYY-MM
    model     SARIMA, Prophet, SeasonalNaive, Persistence, ETS
    forecast  the model's median (p50), clipped at 0: the value the published WAPE scores
    actual    the actual ridership (trips in the month)
    lower, upper  the model's OWN p10/p90 band (never a calibrated one). SARIMA and Prophet have
              one; seasonal naive's is the fixed +/-20% band benchmarks.py gives it; ETS and
              persistence have none, so these are empty for them.
Numbers are rounded to 2 decimals.

Hard check before anything is written (the run stops and writes nothing on a mismatch), computed
from the rows exactly as they are written:
    * WAPE per window equals website/data/backtest_windows.json (SARIMA, Prophet, SeasonalNaive),
      docs/ets_baseline.json (ETS) and docs/significance.json (Persistence);
    * own-band coverage equals backtest_windows.json's coverage_own_band (SARIMA, Prophet,
      SeasonalNaive);
    * the number of stations where SARIMA's WAPE is lower than Prophet's / seasonal naive's equals
      backtest_windows.json's stations_sarima_beats, and on the test window the count against ETS
      equals docs/ets_baseline.json.

Run from the repository root (a few minutes: SARIMA and Prophet are fitted 50 x 3 times):
    uv run python scripts/window_forecasts.py
Writes docs/window_forecasts.csv. SARIMA refits can move a handful of values by about 1 trip (see
README), so a rerun may differ in a few digits while every checked number stays the same.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evaluation.metrics import coverage  # noqa: E402
from models.baselines import benchmarks  # noqa: E402
from models.baselines.backtest_windows import PUBLISHED_WINDOW, WINDOWS, check_windows, window_frames  # noqa: E402

# scripts/ is not a package, so load ets_baseline.py by path (it loads significance.py the same way).
_spec = importlib.util.spec_from_file_location("ets_baseline", ROOT / "scripts" / "ets_baseline.py")
ets = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ets)
significance = ets.significance

log = logging.getLogger("window_forecasts")

OUT = Path("docs/window_forecasts.csv")
DATA = Path("website/data")
ETS_JSON = Path("docs/ets_baseline.json")
SIGNIFICANCE_JSON = Path("docs/significance.json")
MODELS = ["SARIMA", "Prophet", "SeasonalNaive", "Persistence", "ETS"]
BAND_MODELS = ["SARIMA", "Prophet", "SeasonalNaive"]  # models whose band is checked against backtest_windows.json
COLUMNS = ["window", "station", "month", "model", "forecast", "actual", "lower", "upper"]


# ── Forecasts ──────────────────────────────────────────────────────────────────

def persistence_forecast(train: pd.DataFrame, test: pd.DataFrame) -> pd.DataFrame:
    """Every test month of a station = the station's last training month (the origin month).
    No band: p10 and p90 are NaN."""
    last = train.sort_values("timestamp").groupby("station_id")["ridership"].last()
    out = test[["timestamp", "station_id"]].copy()
    out["p50"] = out["station_id"].map(last).astype(float)
    out["p10"] = np.nan
    out["p90"] = np.nan
    return out


def ets_config(ets_json: dict) -> dict:
    """The ETS candidate chosen on the tuning window, looked up by name in ets_baseline.CANDIDATES."""
    chosen = ets_json["selection"]["chosen"]
    return next(c for c in ets.CANDIDATES if c["name"] == chosen)


def model_forecasts(df: pd.DataFrame, cfg: dict, window: dict, ets_cfg: dict, scratch: Path) -> dict[str, pd.DataFrame]:
    """Every model's forecasts for one window, keyed by model name. Each frame has timestamp,
    station_id, p10, p50, p90 (p10/p90 NaN when the model has no band)."""
    from models.baselines.arima import run_arima_all_stations
    from models.baselines.prophet_baseline import run_prophet_all_stations

    freq = cfg["data"].get("resample_freq", "MS")
    horizon = cfg["data"].get("forecast_horizon_steps") or cfg["chronos2"].get("prediction_length_steps")
    fit = benchmarks.match_store_tz(df, pd.Timestamp(window["fit_through"]))
    train, test = window_frames(df, cfg, window)

    out = {}
    log.info("[%s] SARIMA", window["id"])
    out["SARIMA"] = run_arima_all_stations(df, cfg, output_dir=scratch / "arima", train_cutoff=fit,
                                           horizon_steps=horizon, freq=freq)
    log.info("[%s] Prophet", window["id"])
    out["Prophet"] = run_prophet_all_stations(df, cfg, output_dir=scratch / "prophet", train_cutoff=fit,
                                              horizon_steps=horizon, freq=freq)
    out["SeasonalNaive"] = benchmarks.seasonal_naive_forecast(train, test, freq)
    out["Persistence"] = persistence_forecast(train, test)
    log.info("[%s] ETS (%s)", window["id"], ets_cfg["name"])
    ets_preds, _, _ = ets.forecast_window(df, cfg, window, ets_cfg)
    out["ETS"] = ets_preds.assign(p10=np.nan, p90=np.nan)  # ETS gives no band here
    return out


def window_rows(window_id: str, test: pd.DataFrame, preds: pd.DataFrame, model: str) -> pd.DataFrame:
    """One output row per scored station-month: the test rows joined to the model's forecasts."""
    p = preds[["timestamp", "station_id", "p10", "p50", "p90"]]
    m = test[["timestamp", "station_id", "ridership"]].merge(p, on=["timestamp", "station_id"],
                                                              how="left", validate="one_to_one")
    return pd.DataFrame({
        "window": window_id,
        "station": m["station_id"].astype(str),
        "month": pd.to_datetime(m["timestamp"]).dt.strftime("%Y-%m"),
        "model": model,
        "forecast": np.maximum(m["p50"].astype(float), 0).round(2),
        "actual": m["ridership"].astype(float).round(2),
        "lower": m["p10"].astype(float).round(2),
        "upper": m["p90"].astype(float).round(2),
    })


def build_rows(df: pd.DataFrame, cfg: dict, ets_cfg: dict, forecaster=model_forecasts) -> pd.DataFrame:
    """All windows x models, in the output's row order. `forecaster` is model_forecasts; tests
    pass a stand-in so no model is fitted."""
    check_windows(WINDOWS, cfg)
    parts = []
    with tempfile.TemporaryDirectory(prefix="window-forecasts-") as tmp:
        for w in WINDOWS:
            _, test = window_frames(df, cfg, w)
            preds = forecaster(df, cfg, w, ets_cfg, Path(tmp) / w["id"])
            for model in MODELS:
                parts.append(window_rows(w["id"], test, preds[model], model))
    rows = pd.concat(parts, ignore_index=True)
    order = {"window": [w["id"] for w in WINDOWS], "model": MODELS}
    for col, cats in order.items():
        rows[col] = pd.Categorical(rows[col], categories=cats, ordered=True)
    rows = rows.sort_values(["window", "model", "station", "month"], kind="stable").reset_index(drop=True)
    for col in order:
        rows[col] = rows[col].astype(str)
    return rows[COLUMNS]


# ── The hard check ─────────────────────────────────────────────────────────────

def window_summary(rows: pd.DataFrame) -> pd.DataFrame:
    """Per window x model: n, pooled WAPE (2 dp), own-band coverage (2 dp; NaN without a band) and
    the number of stations where SARIMA's six-month WAPE is lower than this model's."""
    out = []
    for (window, model), g in rows.groupby(["window", "model"], sort=False):
        sarima = rows[(rows["window"] == window) & (rows["model"] == "SARIMA")]
        per_model = significance.station_wape(g.rename(columns={"station": "station_id"}), "forecast")
        per_sarima = significance.station_wape(sarima.rename(columns={"station": "station_id"}), "forecast")
        has_band = g["lower"].notna().all()
        out.append({
            "window": window, "model": model, "n": len(g), "stations": g["station"].nunique(),
            "wape": round(significance.wape(g["actual"], g["forecast"]), 2),
            "coverage": round(coverage(g["actual"].to_numpy(), g["lower"].to_numpy(), g["upper"].to_numpy()), 2)
                        if has_band else np.nan,
            "sarima_beats": int((per_sarima < per_model.reindex(per_sarima.index)).sum()),
        })
    return pd.DataFrame(out)


def check_published(rows: pd.DataFrame, backtest: dict, ets_json: dict, significance_json: dict) -> list[str]:
    """Differences between the saved rows and the published numbers. Empty when they all agree."""
    summary = window_summary(rows).set_index(["window", "model"])
    published = {(r["window"], r["model"]): r for r in backtest["rows"]}
    ets_by = {o["window"]: o for o in ets_json["by_origin"]}
    persistence = {o["window"]: o["persistence_wape_pct"] for o in significance_json["baselines_by_origin"]}
    problems = []
    for w in WINDOWS:
        wid = w["id"]
        for model in MODELS:
            if (wid, model) not in summary.index:
                problems.append(f"{wid} {model}: no rows")
                continue
            s = summary.loc[(wid, model)]
            n, stations = int(s["n"]), int(s["stations"])
            if (n, stations) != (300, 50):
                problems.append(f"{wid} {model}: {n} rows over {stations} stations, expected 300 over 50")
            checks = []
            if model in BAND_MODELS:
                pub = published[(wid, model)]
                checks += [("WAPE", s["wape"], pub["wape"]), ("coverage", s["coverage"], pub["coverage_own_band"])]
                if model != "SARIMA":
                    checks.append(("stations SARIMA beats", s["sarima_beats"], pub["stations_sarima_beats"]))
            elif model == "ETS":
                checks.append(("WAPE", s["wape"], ets_by[wid]["ets_wape_pct"]))
                if ets_by[wid]["stations_sarima_beats_ets"] is not None:
                    checks.append(("stations SARIMA beats", s["sarima_beats"], ets_by[wid]["stations_sarima_beats_ets"]))
            elif model == "Persistence":
                checks.append(("WAPE", s["wape"], persistence[wid]))
            for name, ours, theirs in checks:
                if float(ours) != float(theirs):
                    problems.append(f"{wid} {model}: {name} {ours} here vs {theirs} published")
    return problems


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Per-station-month forecasts at all three origins")
    parser.add_argument("--feature-store", type=Path, default=None,
                        help="default: the enriched store if present, else the committed one (as backtest_windows.py)")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)

    path = args.feature_store
    if path is None:
        path = benchmarks.PROCESSED_DIR / "feature_store_enriched.parquet"
        if not path.exists():
            path = benchmarks.PROCESSED_DIR / "feature_store.parquet"
    df = pd.read_parquet(path)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    cfg = benchmarks.load_config()
    ets_json = _load(ETS_JSON)

    rows = build_rows(df, cfg, ets_config(ets_json))
    print(window_summary(rows).to_string(index=False))
    problems = check_published(rows, _load(DATA / "backtest_windows.json"), ets_json, _load(SIGNIFICANCE_JSON))
    if problems:
        log.error("saved forecasts do not reproduce the published numbers; nothing written:\n  %s",
                  "\n  ".join(problems))
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    rows.to_csv(args.out, index=False)
    print(f"every WAPE, coverage and station count equals the published one; wrote {args.out} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
