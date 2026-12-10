#!/usr/bin/env python3
"""Pooled (cross-station) baseline: one linear regression on year-over-year growth, shared by all
50 stations, at the three forecast origins.

Every other model in this project (SARIMA, Prophet, ETS, seasonal naive, persistence, Chronos-1)
is fitted one station at a time. This one learns from all stations together.

In plain words: start from seasonal naive (next July = last July), then correct it by how much
the station has been growing year over year lately. How strongly recent growth carries forward
is learned once, from all 50 stations' history together, not separately for each station.

The model, for station s, origin month T (the last month it may see) and horizon h = 1..6:

    target   g(s, T+h) = log y[s, T+h] - log y[s, T+h-12]        (log year-over-year change)
    features g(s, T), g(s, T-1), g(s, T-2)                       (the last three known changes)
    model    g(s, T+h) ~ a_h + b1_h g(s, T) + b2_h g(s, T-1) + b3_h g(s, T-2)
    forecast y[s, T+h] = y[s, T+h-12] * exp(prediction)

With every coefficient zero the forecast is exactly seasonal naive (a test checks this).

Pooled: a_h, b1_h, b2_h, b3_h are the same numbers for all 50 stations. They are fitted by
least squares (numpy) on rows from every station.

One regression per horizon (the "direct" strategy), not one regression with a horizon dummy. A
dummy would only shift the intercept, so every horizon would share one slope on recent growth.
But how much of this month's growth persists should fade as h grows, and a separate fit per
horizon lets it. Each fit has 4 coefficients and at least 500 rows (50 stations x 10 origins at
the earliest origin), so there is no shortage of data.

Training rows, no leakage: a row is a past pseudo-origin t with t+h <= T, so every target month
in the fit is on or before the forecast origin. The features at t use months <= t only. Data
start is the same as every other model: data.train_start (2022-01) through the origin, via
backtest_windows.window_frames. The store has no 2020-21 rows, and 2019 is before train_start,
so the first year-over-year change is 2023-01 (vs 2022-01) and the first pseudo-origin with three
lags is 2023-03. Year-over-year changes are looked up by calendar month, and a station whose
training months are not contiguous is refused.

Ridge: an optional penalty lam * (b1^2 + b2^2 + b3^2) on the slopes (never the intercept),
lam from RIDGE_GRID. lam is chosen on the 2024-H2 tuning window only (fit at the Jun 2024
origin, score Jul-Dec 2024; lowest pooled WAPE wins, ties to the smaller lam). Only that lam is
used at the Dec 2024 and Jun 2025 origins.

Scoring is the ETS baseline's (scripts/ets_baseline.py), reused by import: same windows, same
50 stations, same 6-month horizon, backtest_windows.score_model for WAPE, and the same anchors
(seasonal naive recomputed equals backtest_windows.json at every origin; SARIMA's test WAPE and
station wins from website/data/forecasts_sarima.json equal the published figures).
Stations where SARIMA beats pooled need SARIMA's per-row forecasts. On the test window they come
from website/data/forecasts_sarima.json. On the two earlier windows SARIMA's and ETS's per-row
forecasts come from docs/window_forecasts.csv (scripts/window_forecasts.py) when that file exists;
without it those counts are null. SARIMA's bias on the earlier windows stays null.

Run from the repository root (a few seconds):
    uv run python scripts/pooled_baseline.py
Writes docs/pooled_baseline.json and docs/pooled_forecasts.csv (the per-station-month forecasts at
all three origins, in the columns of docs/window_forecasts.csv, so scripts/significance.py can test
SARIMA against this model the same way it tests the others). Nothing carries a timestamp, so reruns
write the same bytes.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from models.baselines import benchmarks  # noqa: E402
from models.baselines.backtest_windows import (  # noqa: E402
    PUBLISHED_WINDOW, WINDOWS, check_windows, window_frames,
)


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ets = _load("ets_baseline")          # score_window, pooled_wape, check_anchors: the same scoring
significance = ets.significance      # wape, station_wape

log = logging.getLogger("pooled_baseline")

OUT = Path("docs/pooled_baseline.json")
FORECASTS_OUT = Path("docs/pooled_forecasts.csv")
# The columns of docs/window_forecasts.csv (scripts/window_forecasts.py), so the two files read alike.
CSV_COLUMNS = ["window", "station", "month", "model", "forecast", "actual", "lower", "upper"]
CSV_MODEL = "pooled"   # the model column's value in docs/pooled_forecasts.csv
DATA = Path("website/data")
ETS_JSON = Path("docs/ets_baseline.json")
SIGNIFICANCE_JSON = Path("docs/significance.json")
COMMAND = "uv run python scripts/pooled_baseline.py"
LABEL = "Pooled"
TUNING_WINDOW = "2024-H2"
N_LAGS = 3
SEASON = 12
# Order is the tie-break: plain least squares first, then more shrinkage.
RIDGE_GRID = [0.0, 0.1, 1.0, 10.0, 100.0]
FEATURES = ["intercept", "g_T", "g_T-1", "g_T-2"]


# ── Data: log ridership and year-over-year change, by calendar month ───────────

def log_panel(train: pd.DataFrame) -> pd.DataFrame:
    """Station x month (pd.Period 'M') table of log ridership over the training rows. Raises
    ValueError if a station's months are not contiguous or a value is not positive."""
    t = train.assign(month=pd.DatetimeIndex(train["timestamp"]).tz_localize(None).to_period("M"),
                     station_id=train["station_id"].astype(str))
    if (t["ridership"] <= 0).any() or t["ridership"].isna().any():
        raise ValueError("ridership must be positive to take logs")
    wide = t.pivot(index="station_id", columns="month", values="ridership").astype(float)
    full = pd.period_range(wide.columns.min(), wide.columns.max(), freq="M")
    wide = wide.reindex(columns=full)
    for sid, row in wide.iterrows():
        present = row.notna().to_numpy()
        first, last = present.argmax(), len(present) - present[::-1].argmax()
        if not present[first:last].all():
            raise ValueError(f"station {sid}: training months are not contiguous")
    return np.log(wide)


def yoy(logp: pd.DataFrame) -> pd.DataFrame:
    """g[m] = log y[m] - log y[m-12], looked up by calendar month (NaN where m-12 is absent)."""
    prev = logp.copy()
    prev.columns = prev.columns + SEASON  # the value at m-12 now sits in column m
    return logp - prev.reindex(columns=logp.columns)


def design_rows(train: pd.DataFrame, origin: pd.Period, horizon: int) -> pd.DataFrame:
    """Training rows for one horizon: one per station and pseudo-origin t with every feature and
    the target known and target month t+horizon <= origin. Columns: station_id, t, target_month,
    g_T, g_T-1, g_T-2 (the changes at t, t-1, t-2) and target (the change at t+horizon)."""
    g = yoy(log_panel(train))
    months = [m for m in g.columns if m + horizon <= origin]
    out = []
    for t in months:
        if any(t - k not in g.columns for k in range(N_LAGS)) or t + horizon not in g.columns:
            continue
        block = pd.DataFrame({"station_id": g.index, "t": t, "target_month": t + horizon})
        for k in range(N_LAGS):
            block[FEATURES[1 + k]] = g[t - k].to_numpy()
        block["target"] = g[t + horizon].to_numpy()
        out.append(block)
    rows = pd.concat(out, ignore_index=True) if out else pd.DataFrame(
        columns=["station_id", "t", "target_month", *FEATURES[1:], "target"])
    return rows.dropna().reset_index(drop=True)


def fit_ridge(X: np.ndarray, y: np.ndarray, lam: float) -> np.ndarray:
    """Least squares with penalty lam * sum(slope^2); column 0 (the intercept) is not penalized.
    Solved as an augmented least-squares problem with numpy."""
    k = X.shape[1]
    penalty = np.sqrt(lam) * np.eye(k)[1:]
    A = np.vstack([X, penalty])
    b = np.concatenate([y, np.zeros(k - 1)])
    coef, *_ = np.linalg.lstsq(A, b, rcond=None)
    return coef


def _X(rows: pd.DataFrame) -> np.ndarray:
    return np.column_stack([np.ones(len(rows)), rows[FEATURES[1:]].to_numpy(dtype=float)])


# ── One window ─────────────────────────────────────────────────────────────────

def fit_window(train: pd.DataFrame, origin: pd.Period, horizons: int, lam: float) -> tuple[dict, dict]:
    """({h: coefficients}, {h: training-row info}) at one origin."""
    coefs, info = {}, {}
    for h in range(1, horizons + 1):
        rows = design_rows(train, origin, h)
        if len(rows) < len(FEATURES):
            raise RuntimeError(f"horizon {h} at origin {origin}: only {len(rows)} training rows")
        coefs[h] = fit_ridge(_X(rows), rows["target"].to_numpy(dtype=float), lam)
        info[h] = {"rows": int(len(rows)), "stations": int(rows["station_id"].nunique()),
                   "first_t": str(rows["t"].min()), "last_t": str(rows["t"].max()),
                   "last_target_month": str(rows["target_month"].max())}
    return coefs, info


def forecast_window(df: pd.DataFrame, cfg: dict, window: dict, lam: float,
                    coefs: dict | None = None) -> tuple[pd.DataFrame, dict]:
    """(forecasts, fit info) for every test row of the window. Forecasts carry timestamp,
    station_id, p10 = p50 = p90 (no band) and h. `coefs` overrides the fit (tests use it)."""
    train, test = window_frames(df, cfg, window)
    origin = pd.Period(window["fit_through"], freq="M")
    horizons = int(cfg["data"]["forecast_horizon_steps"])
    info = {}
    if coefs is None:
        coefs, info = fit_window(train, origin, horizons, lam)
    logp = log_panel(train)
    g = yoy(logp)
    feats = np.column_stack([np.ones(len(g))] + [g[origin - k].to_numpy() for k in range(N_LAGS)])
    if not np.isfinite(feats).all():
        bad = g.index[~np.isfinite(feats).all(axis=1)].tolist()
        raise ValueError(f"origin {origin}: year-over-year features missing for stations {bad}")
    feat = pd.DataFrame(feats, index=g.index)

    t = test.assign(_sid=test["station_id"].astype(str),
                    _month=pd.DatetimeIndex(test["timestamp"]).tz_localize(None).to_period("M"))
    h = np.array([(m - origin).n for m in t["_month"]])
    if h.min() < 1 or h.max() > horizons:
        raise ValueError(f"test months outside 1..{horizons} steps after {origin}")
    base = np.array([logp.at[s, m - SEASON] for s, m in zip(t["_sid"], t["_month"])])
    pred = np.array([feat.loc[s].to_numpy() @ coefs[k] for s, k in zip(t["_sid"], h)])
    p50 = np.exp(base + pred)
    preds = pd.DataFrame({"timestamp": test["timestamp"].to_numpy(), "station_id": test["station_id"].to_numpy(),
                          "p10": p50, "p50": p50, "p90": p50, "h": h})
    return preds, {"coefficients": coefs, "training_rows": info}


def bias_pct(actual, forecast) -> float:
    """sum(forecast - actual) / sum(actual) * 100; positive means over-forecast."""
    a, f = np.asarray(actual, dtype=float), np.asarray(forecast, dtype=float)
    return float((f - a).sum() / a.sum() * 100)


def window_bias(df: pd.DataFrame, cfg: dict, window: dict, preds: pd.DataFrame) -> float:
    _, test = window_frames(df, cfg, window)
    m = test[["timestamp", "station_id", "ridership"]].merge(
        preds[["timestamp", "station_id", "p50"]], on=["timestamp", "station_id"], how="left", validate="one_to_one")
    return bias_pct(m["ridership"], np.maximum(m["p50"], 0))


def forecast_csv_rows(df: pd.DataFrame, cfg: dict, window: dict, preds: pd.DataFrame) -> pd.DataFrame:
    """One window's forecasts as rows of docs/pooled_forecasts.csv: window, station, month,
    model ("pooled"), forecast and actual rounded to 2 decimals as in docs/window_forecasts.csv,
    and lower/upper left empty (this model has no band). Sorted by station, then month."""
    _, test = window_frames(df, cfg, window)
    m = test[["timestamp", "station_id", "ridership"]].merge(
        preds[["timestamp", "station_id", "p50"]], on=["timestamp", "station_id"], how="left", validate="one_to_one")
    rows = pd.DataFrame({
        "window": window["id"],
        "station": m["station_id"].astype(str),
        "month": pd.to_datetime(m["timestamp"]).dt.strftime("%Y-%m"),
        "model": CSV_MODEL,
        "forecast": np.maximum(m["p50"].astype(float), 0).round(2),
        "actual": m["ridership"].astype(float).round(2),
        "lower": np.nan,   # written as an empty field
        "upper": np.nan,
    })
    return rows.sort_values(["station", "month"], kind="stable").reset_index(drop=True)[CSV_COLUMNS]


# ── Ridge selection: the tuning window only ────────────────────────────────────

def select_lambda(df: pd.DataFrame, cfg: dict, grid: list[float] = RIDGE_GRID,
                  windows: list[dict] = WINDOWS, tuning_window: str = TUNING_WINDOW) -> tuple[float, list[dict]]:
    """(chosen lam, tuning table). Each lam is fitted at the tuning origin and scored on the
    tuning months only; lowest unrounded pooled WAPE wins, ties to the earlier (smaller) lam."""
    window = next(w for w in windows if w["id"] == tuning_window)
    table = []
    for lam in grid:
        preds, _ = forecast_window(df, cfg, window, lam)
        s = ets.score_window(df, cfg, window, preds, f"{LABEL} lam={lam:g}")
        table.append({"ridge_lambda": lam, "tuning_wape": s["wape"], "tuning_wape_unrounded": s["wape_unrounded"]})
    best = min(range(len(table)), key=lambda i: (table[i]["tuning_wape_unrounded"], i))
    return grid[best], table


# ── Published comparators ──────────────────────────────────────────────────────

def _test_rows(df: pd.DataFrame, cfg: dict, window: dict, pooled: pd.DataFrame) -> pd.DataFrame:
    """Test-window rows keyed by str station_id and 'YYYY-MM': actual, Pooled, and the committed
    SARIMA, seasonal-naive (website/data) and ETS (docs/ets_baseline.json) p50."""
    _, test = window_frames(df, cfg, window)
    rows = pd.DataFrame({"station_id": test["station_id"].astype(str).to_numpy(),
                         "month": pd.to_datetime(test["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                         "actual": test["ridership"].to_numpy(dtype=float)})
    p = pd.DataFrame({"station_id": pooled["station_id"].astype(str).to_numpy(),
                      "month": pd.to_datetime(pooled["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                      LABEL: pooled["p50"].to_numpy(dtype=float)})
    rows = rows.merge(p, on=["station_id", "month"], how="inner", validate="one_to_one")
    for model, fname in (("SARIMA", "forecasts_sarima.json"), ("SeasonalNaive", "forecasts_seasonal_naive.json")):
        f = pd.DataFrame(json.loads((DATA / fname).read_text(encoding="utf-8")))
        f = f.assign(station_id=f["station_id"].astype(str))[["station_id", "month", "p50"]].rename(columns={"p50": model})
        rows = rows.merge(f, on=["station_id", "month"], how="inner", validate="one_to_one")
    e = pd.DataFrame(json.loads(ETS_JSON.read_text(encoding="utf-8"))["test_window_forecasts"])
    e = e.assign(station_id=e["station_id"].astype(str))[["station_id", "month", "p50"]].rename(columns={"p50": "ETS"})
    rows = rows.merge(e, on=["station_id", "month"], how="inner", validate="one_to_one")
    if len(rows) != 300 or rows["station_id"].nunique() != 50:
        raise RuntimeError(f"expected 300 test rows over 50 stations, got {len(rows)} over {rows['station_id'].nunique()}")
    return rows.sort_values(["station_id", "month"]).reset_index(drop=True)


# ── The run ────────────────────────────────────────────────────────────────────

def run(df: pd.DataFrame, cfg: dict, store_path: str) -> tuple[dict, pd.DataFrame]:
    """(the docs/pooled_baseline.json content, the docs/pooled_forecasts.csv rows)."""
    check_windows(WINDOWS, cfg)
    backtest = json.loads((DATA / "backtest_windows.json").read_text(encoding="utf-8"))
    published = {(r["window"], r["model"]): r for r in backtest["rows"]}
    persistence = {o["window"]: o["persistence_wape_pct"] for o in
                   json.loads(SIGNIFICANCE_JSON.read_text(encoding="utf-8"))["baselines_by_origin"]}
    ets_wape = {o["window"]: o["ets_wape_pct"] for o in json.loads(ETS_JSON.read_text(encoding="utf-8"))["by_origin"]}
    ets.check_anchors(df, cfg, published)

    lam, tuning = select_lambda(df, cfg)
    log.info("ridge lambda chosen on %s: %g", TUNING_WINDOW, lam)

    origins, test_rows, csv_parts = [], None, []
    for w in WINDOWS:
        preds, fit = forecast_window(df, cfg, w, lam)
        csv_parts.append(forecast_csv_rows(df, cfg, w, preds))
        s = ets.score_window(df, cfg, w, preds, LABEL)
        entry = {
            "window": w["id"], "origin": w["fit_through"][:7], "months": f"{w['first_month']} to {w['last_month']}",
            "role": "tuning (ridge lambda chosen here)" if w["id"] == TUNING_WINDOW
                    else ("test (published holdout)" if w["id"] == PUBLISHED_WINDOW else "untuned"),
            "n": s["n"],
            "pooled_wape_pct": s["wape"],
            "pooled_bias_pct": round(window_bias(df, cfg, w, preds), 2),
            "sarima_wape_pct": published[(w["id"], "SARIMA")]["wape"],
            "ets_wape_pct": ets_wape[w["id"]],
            "prophet_wape_pct": published[(w["id"], "Prophet")]["wape"],
            "seasonal_naive_wape_pct": published[(w["id"], "SeasonalNaive")]["wape"],
            "persistence_wape_pct": persistence[w["id"]],
            "training_rows_by_horizon": {str(h): v for h, v in fit["training_rows"].items()},
            "coefficients_by_horizon": {str(h): dict(zip(FEATURES, (round(float(c), 4) for c in cf)))
                                        for h, cf in fit["coefficients"].items()},
        }
        if w["id"] == PUBLISHED_WINDOW:
            rows = _test_rows(df, cfg, w, preds)
            sarima_check = round(significance.wape(rows["actual"], rows["SARIMA"]), 2)
            if sarima_check != entry["sarima_wape_pct"]:
                raise RuntimeError(f"SARIMA test WAPE {sarima_check} from forecasts_sarima.json "
                                   f"vs {entry['sarima_wape_pct']} published")
            per = {m: significance.station_wape(rows, m) for m in ("SARIMA", "SeasonalNaive", "ETS", LABEL)}
            sn_wins = int((per["SARIMA"] < per["SeasonalNaive"]).sum())
            if sn_wins != published[(w["id"], "SeasonalNaive")]["stations_sarima_beats"]:
                raise RuntimeError(f"SARIMA beats seasonal naive at {sn_wins} stations here vs "
                                   f"{published[(w['id'], 'SeasonalNaive')]['stations_sarima_beats']} published")
            entry["sarima_bias_pct"] = round(bias_pct(rows["actual"], rows["SARIMA"]), 2)
            entry["stations_sarima_beats_pooled"] = int((per["SARIMA"] < per[LABEL]).sum())
            entry["stations_pooled_beats_sarima"] = int((per[LABEL] < per["SARIMA"]).sum())
            entry["stations_pooled_beats_ets"] = int((per[LABEL] < per["ETS"]).sum())
            entry["stations_sarima_beats_pooled_source"] = (
                "computed from website/data/forecasts_sarima.json (SARIMA's saved per-row test forecasts)")
            test_rows = rows
            origins.append(entry)
            continue
        # Earlier windows: SARIMA's and ETS's per-row forecasts saved by scripts/window_forecasts.py, if present.
        entry["sarima_bias_pct"] = None
        sarima_saved = ets.saved_window_forecasts(w["id"], "SARIMA")
        if sarima_saved is not None:
            rows = ets.window_rows(df, cfg, w, preds, LABEL, [sarima_saved, ets.saved_window_forecasts(w["id"], "ETS")])
            per = {m: significance.station_wape(rows, m) for m in ("SARIMA", "ETS", LABEL)}
            entry["stations_sarima_beats_pooled"] = int((per["SARIMA"] < per[LABEL]).sum())
            entry["stations_pooled_beats_sarima"] = int((per[LABEL] < per["SARIMA"]).sum())
            entry["stations_pooled_beats_ets"] = int((per[LABEL] < per["ETS"]).sum())
            entry["stations_sarima_beats_pooled_source"] = (
                "computed from docs/window_forecasts.csv (SARIMA's and ETS's saved per-row forecasts at this origin)")
        else:
            entry["stations_sarima_beats_pooled"] = None
            entry["stations_pooled_beats_sarima"] = None
            entry["stations_pooled_beats_ets"] = None
            entry["stations_sarima_beats_pooled_source"] = (
                "not available: SARIMA's per-row forecasts are saved for the test window only "
                "(evaluation/outputs/backtest_windows/ is not committed), and SARIMA is not refit here")
        origins.append(entry)

    for t in tuning:
        t["tuning_wape_unrounded"] = round(t["tuning_wape_unrounded"], 4)

    forecasts = pd.concat(csv_parts, ignore_index=True)   # WINDOWS order, then station, then month
    return {
        "generated_by": "scripts/pooled_baseline.py",
        "command": COMMAND,
        "inputs": [store_path, "configs/model.yaml", "website/data/backtest_windows.json",
                   "website/data/forecasts_sarima.json", "website/data/forecasts_seasonal_naive.json",
                   "docs/ets_baseline.json", "docs/significance.json"],
        "model": {
            "summary": ("seasonal naive corrected by recent year-over-year growth; how much recent growth "
                        "carries forward is one set of coefficients learned from all 50 stations together"),
            "pooled": True,
            "target": "log y[T+h] - log y[T+h-12] (log year-over-year change of the forecast month)",
            "features": "intercept + the station's log year-over-year change at T, T-1, T-2",
            "forecast": "y[T+h-12] * exp(prediction)",
            "per_horizon": ("one regression per horizon h = 1..6 (direct strategy), so the weight on recent "
                            "growth can fade with h; a horizon dummy would only shift the intercept"),
            "fit": "numpy least squares, ridge penalty on the three slopes only (never the intercept)",
            "training_rows": ("pseudo-origins t with t+h <= origin from data.train_start (2022-01) through the "
                              "origin, as backtest_windows.window_frames; the first year-over-year change is "
                              "2023-01, so the first pseudo-origin with three lags is 2023-03"),
            "horizon_months": int(cfg["data"]["forecast_horizon_steps"]),
            "stations": 50,
            "band": "none: p10 = p90 = p50, so coverage is not reported",
            "dependencies": "numpy and pandas only",
        },
        "definitions": {
            "wape": ("sum |max(p50, 0) - actual| / sum actual * 100, pooled over the window's 300 "
                     "station-months (evaluation.metrics.wape via backtest_windows.score_model)"),
            "bias_pct": "sum(p50 - actual) / sum(actual) * 100; positive means over-forecast",
            "stations_sarima_beats_pooled": "stations where SARIMA's own six-month WAPE is lower than Pooled's",
            "sarima_wape_pct, prophet_wape_pct, seasonal_naive_wape_pct": "website/data/backtest_windows.json",
            "ets_wape_pct": "docs/ets_baseline.json",
            "persistence_wape_pct": "docs/significance.json (last observed month carried forward)",
        },
        "selection": {
            "rule": (f"fit every ridge lambda at the {TUNING_WINDOW} origin (2024-06) and score it on Jul-Dec 2024 "
                     "only; lowest pooled WAPE wins, ties to the smaller lambda. 2025 months never enter the choice."),
            "tuning_window": TUNING_WINDOW,
            "candidates": tuning,
            "chosen_ridge_lambda": lam,
        },
        "by_origin": origins,
        "anchors": [
            "seasonal naive recomputed through window_frames + score_model equals backtest_windows.json at all three origins",
            "SARIMA test WAPE from forecasts_sarima.json equals backtest_windows.json (2025-H2)",
            "SARIMA station wins against seasonal naive on 2025-H2 equal backtest_windows.json",
        ],
        "test_window_forecasts": [
            {"station_id": r.station_id, "month": r.month, "actual": round(float(r.actual), 2),
             "p50": round(float(getattr(r, LABEL)), 2)}
            for r in test_rows.itertuples(index=False)
        ],
    }, forecasts


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Pooled year-over-year regression at the three forecast origins")
    parser.add_argument("--feature-store", type=Path, default=None,
                        help="default: the enriched store if present, else the committed one (as backtest_windows.py)")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--forecasts-out", type=Path, default=FORECASTS_OUT)
    args = parser.parse_args(argv)

    start = time.perf_counter()
    path = args.feature_store
    if path is None:
        path = benchmarks.PROCESSED_DIR / "feature_store_enriched.parquet"
        if not path.exists():
            path = benchmarks.PROCESSED_DIR / "feature_store.parquet"
    df = pd.read_parquet(path)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    cfg = benchmarks.load_config()

    result, forecasts = run(df, cfg, str(path))
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    # Fixed line ending so the CSV's bytes do not depend on the operating system.
    forecasts.to_csv(args.forecasts_out, index=False, lineterminator="\n")

    for c in result["selection"]["candidates"]:
        print(f"tuning lambda={c['ridge_lambda']:g}: {c['tuning_wape']:.2f}%")
    print(f"chosen lambda: {result['selection']['chosen_ridge_lambda']:g}")
    for o in result["by_origin"]:
        beats = o["stations_sarima_beats_pooled"]
        print(f"{o['window']} (origin {o['origin']}): Pooled {o['pooled_wape_pct']:.2f}% (bias {o['pooled_bias_pct']:+.2f}%), "
              f"SARIMA {o['sarima_wape_pct']:.2f}%, ETS {o['ets_wape_pct']:.2f}%, Prophet {o['prophet_wape_pct']:.2f}%, "
              f"seasonal naive {o['seasonal_naive_wape_pct']:.2f}%, persistence {o['persistence_wape_pct']:.2f}%; "
              f"SARIMA beats Pooled at {beats if beats is not None else 'n/a'} stations")
    print(f"wrote {args.out} and {args.forecasts_out} ({len(forecasts)} rows) in {time.perf_counter() - start:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
