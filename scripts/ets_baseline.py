#!/usr/bin/env python3
"""ETS (Holt-Winters exponential smoothing) baseline at the three forecast origins.

The standard alternative to SARIMA for short seasonal series, scored exactly as the other models
in models/baselines/backtest_windows.py are scored:

    window    fit through   forecast
    2024-H2   2024-06-30    Jul-Dec 2024   (the tuning window)
    2025-H1   2024-12-31    Jan-Jun 2025
    2025-H2   2025-06-30    Jul-Dec 2025   (the published test window)

Same windows (backtest_windows.WINDOWS, checked against configs/model.yaml), same training rows
(backtest_windows.window_frames: data.train_start 2022-01-01 through the origin), same 50
stations, same 6-step horizon and the same scoring (backtest_windows.score_model, i.e.
benchmarks.compute_metrics: WAPE = sum |max(p50, 0) - actual| / sum actual * 100 over the
window's 300 station-months).

Model: statsmodels ExponentialSmoothing, one fit per station, additive trend (plain or damped)
and additive or multiplicative 12-month seasonality, initialization_method="estimated".

Configuration selection uses the tuning window only. Each of the four candidates is fitted at the
Jun 2024 origin and scored on Jul-Dec 2024; the lowest pooled WAPE wins (ties: the earlier
candidate in CANDIDATES). Only the chosen configuration is then fitted at the Dec 2024 and Jun
2025 origins, so nothing about the choice depends on a later month.

Fallback, fixed before any result was seen: a station's fit fails when it raises, or when its
forecast is non-finite, not positive, or above FALLBACK_MAX_RATIO times the station's largest
training month. A failed station gets the seasonal-naive forecast (benchmarks.
seasonal_naive_forecast) and is counted and named in the output. Convergence warnings are
counted separately; they do not trigger the fallback.

SARIMA station wins (stations where SARIMA's own six-month WAPE is lower than ETS's) need SARIMA's
per-row forecasts. On the test window they come from website/data/forecasts_sarima.json. On the
two earlier windows they come from docs/window_forecasts.csv (scripts/window_forecasts.py) when
that file exists, and the counts are checked against docs/significance.json; without the file
those two windows report null.

Anchors checked before anything is written (the run stops on a mismatch):
  * seasonal naive, recomputed through the same window_frames and score_model, equals the
    published backtest_windows.json WAPE at every origin;
  * SARIMA's test WAPE from forecasts_sarima.json equals the published 2025-H2 figure, and its
    station wins against seasonal naive equal the published count.

Run from the repository root (about a minute):
    uv run python scripts/ets_baseline.py
Writes docs/ets_baseline.json. Nothing in it carries a timestamp, so reruns write the same bytes.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evaluation.metrics import wape as metric_wape  # noqa: E402
from models.baselines import benchmarks  # noqa: E402
from models.baselines.backtest_windows import (  # noqa: E402
    PUBLISHED_WINDOW, WINDOWS, check_windows, score_model, window_frames,
)

_spec = importlib.util.spec_from_file_location("significance", ROOT / "scripts" / "significance.py")
significance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(significance)

log = logging.getLogger("ets_baseline")

OUT = Path("docs/ets_baseline.json")
DATA = Path("website/data")
SIGNIFICANCE_JSON = Path("docs/significance.json")
# SARIMA's per-row forecasts at all three origins (scripts/window_forecasts.py); optional.
WINDOW_FORECASTS = Path("docs/window_forecasts.csv")
COMMAND = "uv run python scripts/ets_baseline.py"
LABEL = "ETS"
TUNING_WINDOW = "2024-H2"
SEASONAL_PERIODS = 12
INITIALIZATION = "estimated"
FALLBACK_MAX_RATIO = 3.0

# Order is the tie-break: the simpler (undamped, additive) form first.
CANDIDATES = [
    {"name": "trend=add, seasonal=add", "trend": "add", "damped_trend": False, "seasonal": "add"},
    {"name": "trend=add damped, seasonal=add", "trend": "add", "damped_trend": True, "seasonal": "add"},
    {"name": "trend=add, seasonal=mul", "trend": "add", "damped_trend": False, "seasonal": "mul"},
    {"name": "trend=add damped, seasonal=mul", "trend": "add", "damped_trend": True, "seasonal": "mul"},
]


# ── One station ────────────────────────────────────────────────────────────────

def station_series(train: pd.DataFrame, station_id: str) -> pd.Series:
    """The station's training ridership as a month-start series. ExponentialSmoothing works by
    position, so a missing month would silently shift the season: raise ValueError on a gap."""
    g = train[train["station_id"].astype(str) == str(station_id)].sort_values("timestamp")
    idx = pd.DatetimeIndex(g["timestamp"]).tz_localize(None).to_period("M").to_timestamp()
    expected = pd.date_range(idx.min(), idx.max(), freq="MS")
    if len(idx) != len(expected) or not (idx == expected).all():
        raise ValueError(f"station {station_id}: training months are not contiguous")
    return pd.Series(g["ridership"].to_numpy(dtype=float), index=pd.DatetimeIndex(expected, freq="MS"))


def fit_forecast(y: pd.Series, config: dict, horizon: int) -> tuple[np.ndarray | None, str | None, int]:
    """(forecast, failure reason, convergence warnings) for one station and configuration.
    The forecast is None and the reason set when the fit fails under the fallback rule."""
    from statsmodels.tsa.holtwinters import ExponentialSmoothing
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            fit = ExponentialSmoothing(
                y, trend=config["trend"], damped_trend=config["damped_trend"],
                seasonal=config["seasonal"], seasonal_periods=SEASONAL_PERIODS,
                initialization_method=INITIALIZATION,
            ).fit()
            forecast = np.asarray(fit.forecast(horizon), dtype=float)
        except Exception as exc:  # any fitting error falls back; the reason is recorded
            return None, f"raised {type(exc).__name__}: {exc}", 0
    n_conv = sum("Convergence" in w.category.__name__ or "converge" in str(w.message).lower() for w in caught)
    if forecast.shape != (horizon,) or not np.isfinite(forecast).all():
        return None, "non-finite forecast", n_conv
    if (forecast <= 0).any():
        return None, "forecast not positive", n_conv
    if forecast.max() > FALLBACK_MAX_RATIO * float(y.max()):
        return None, f"forecast above {FALLBACK_MAX_RATIO:g}x the training maximum", n_conv
    return forecast, None, n_conv


# ── One window ─────────────────────────────────────────────────────────────────

def forecast_window(df: pd.DataFrame, cfg: dict, window: dict, config: dict) -> tuple[pd.DataFrame, list[dict], list[str]]:
    """(forecasts, failures, stations with a convergence warning) for every station in the window's test rows.
    Forecasts have timestamp, station_id, p10, p50, p90 (p10 = p90 = p50: ETS gives no band
    here) and fallback."""
    train, test = window_frames(df, cfg, window)
    freq = cfg["data"].get("resample_freq", "MS")
    naive = benchmarks.seasonal_naive_forecast(train, test, freq)
    rows, failures, conv_stations = [], [], []
    for station_id, grp in test.groupby("station_id"):
        grp = grp.sort_values("timestamp")
        forecast, reason, conv = fit_forecast(station_series(train, station_id), config, len(grp))
        if conv:
            conv_stations.append(str(station_id))
        fallback = forecast is None
        if fallback:
            failures.append({"station_id": str(station_id), "reason": reason})
            forecast = naive[naive["station_id"] == station_id].sort_values("timestamp")["p50"].to_numpy(dtype=float)
        p50 = np.maximum(forecast, 0)
        rows.append(pd.DataFrame({"timestamp": grp["timestamp"].to_numpy(), "station_id": station_id,
                                  "p10": p50, "p50": p50, "p90": p50, "fallback": fallback}))
    return pd.concat(rows, ignore_index=True), failures, conv_stations


def pooled_wape(test: pd.DataFrame, preds: pd.DataFrame) -> float:
    """Unrounded pooled WAPE (percent), as compute_metrics computes it: p50 clipped at 0."""
    m = test[["timestamp", "station_id", "ridership"]].merge(
        preds[["timestamp", "station_id", "p50"]], on=["timestamp", "station_id"], how="left")
    return metric_wape(m["ridership"].to_numpy(dtype=float), np.maximum(m["p50"].to_numpy(dtype=float), 0))


def score_window(df: pd.DataFrame, cfg: dict, window: dict, preds: pd.DataFrame, label: str = LABEL) -> dict:
    """WAPE through backtest_windows.score_model (the published scoring), plus the unrounded value."""
    train, test = window_frames(df, cfg, window)
    overall, _ = score_model(test, train, preds, label)
    exact = pooled_wape(test, preds)
    if round(exact, 2) != overall["WAPE_%"]:
        raise RuntimeError(f"{label} {window['id']}: pooled WAPE {exact} disagrees with score_model {overall['WAPE_%']}")
    return {"wape": overall["WAPE_%"], "wape_unrounded": exact, "n": int(overall["n"]),
            "n_expected": int(overall["n_expected"])}


# ── Configuration selection: the tuning window only ────────────────────────────

def select_config(df: pd.DataFrame, cfg: dict, candidates: list[dict] = CANDIDATES,
                  windows: list[dict] = WINDOWS, tuning_window: str = TUNING_WINDOW) -> tuple[dict, list[dict]]:
    """(chosen candidate, tuning table). Every candidate is fitted at the tuning window's origin
    and scored on the tuning window's months, nothing else; the lowest unrounded pooled WAPE wins,
    ties going to the earlier candidate."""
    window = next(w for w in windows if w["id"] == tuning_window)
    table = []
    for c in candidates:
        preds, failures, conv = forecast_window(df, cfg, window, c)
        s = score_window(df, cfg, window, preds, f"{LABEL} {c['name']}")
        table.append({"name": c["name"], "trend": c["trend"], "damped_trend": c["damped_trend"],
                      "seasonal": c["seasonal"], "tuning_wape": s["wape"],
                      "tuning_wape_unrounded": s["wape_unrounded"], "fit_failures": len(failures),
                      "fallback_stations": [f["station_id"] for f in failures],
                      "convergence_warning_stations": conv})
    best = min(range(len(table)), key=lambda i: (table[i]["tuning_wape_unrounded"], i))
    return candidates[best], table


# ── Published comparators ──────────────────────────────────────────────────────

def _test_rows(df: pd.DataFrame, cfg: dict, window: dict, ets: pd.DataFrame) -> pd.DataFrame:
    """Test-window rows: station_id, month, actual, ETS and the committed SARIMA and seasonal-naive
    p50, keyed by str station_id and 'YYYY-MM'."""
    _, test = window_frames(df, cfg, window)
    rows = pd.DataFrame({"station_id": test["station_id"].astype(str).to_numpy(),
                         "month": pd.to_datetime(test["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                         "actual": test["ridership"].to_numpy(dtype=float)})
    e = pd.DataFrame({"station_id": ets["station_id"].astype(str).to_numpy(),
                      "month": pd.to_datetime(ets["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                      LABEL: ets["p50"].to_numpy(dtype=float), "fallback": ets["fallback"].to_numpy()})
    rows = rows.merge(e, on=["station_id", "month"], how="inner", validate="one_to_one")
    for model, fname in (("SARIMA", "forecasts_sarima.json"), ("SeasonalNaive", "forecasts_seasonal_naive.json")):
        f = pd.DataFrame(json.loads((DATA / fname).read_text(encoding="utf-8")))
        f = f.assign(station_id=f["station_id"].astype(str))[["station_id", "month", "p50"]].rename(columns={"p50": model})
        rows = rows.merge(f, on=["station_id", "month"], how="inner", validate="one_to_one")
    if len(rows) != 300 or rows["station_id"].nunique() != 50:
        raise RuntimeError(f"expected 300 test rows over 50 stations, got {len(rows)} over {rows['station_id'].nunique()}")
    return rows.sort_values(["station_id", "month"]).reset_index(drop=True)


def saved_window_forecasts(window_id: str, model: str, path: Path = WINDOW_FORECASTS) -> pd.DataFrame | None:
    """One model's saved forecasts for one window from docs/window_forecasts.csv, as columns
    station_id, month and <model>. None if the file does not exist (the counts then stay null)."""
    if not path.exists():
        return None
    saved = pd.read_csv(path, dtype={"station": str})
    saved = saved[(saved["window"] == window_id) & (saved["model"] == model)]
    if len(saved) != 300 or saved["station"].nunique() != 50:
        raise RuntimeError(f"{path}: expected 300 {model} rows over 50 stations for {window_id}, got {len(saved)}")
    return pd.DataFrame({"station_id": saved["station"].to_numpy(), "month": saved["month"].to_numpy(),
                         model: saved["forecast"].to_numpy(dtype=float)})


def window_rows(df: pd.DataFrame, cfg: dict, window: dict, preds: pd.DataFrame, label: str,
                saved: list[pd.DataFrame]) -> pd.DataFrame:
    """Rows of any window: station_id, month, actual, this run's forecast (column `label`) and each
    saved forecast in `saved` (from saved_window_forecasts), keyed by str station_id and 'YYYY-MM'."""
    _, test = window_frames(df, cfg, window)
    rows = pd.DataFrame({"station_id": test["station_id"].astype(str).to_numpy(),
                         "month": pd.to_datetime(test["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                         "actual": test["ridership"].to_numpy(dtype=float)})
    own = pd.DataFrame({"station_id": preds["station_id"].astype(str).to_numpy(),
                        "month": pd.to_datetime(preds["timestamp"]).dt.strftime("%Y-%m").to_numpy(),
                        label: preds["p50"].to_numpy(dtype=float)})
    rows = rows.merge(own, on=["station_id", "month"], how="inner", validate="one_to_one")
    for frame in saved:
        rows = rows.merge(frame, on=["station_id", "month"], how="inner", validate="one_to_one")
    if len(rows) != 300 or rows["station_id"].nunique() != 50:
        raise RuntimeError(f"expected 300 rows over 50 stations, got {len(rows)} over {rows['station_id'].nunique()}")
    return rows.sort_values(["station_id", "month"]).reset_index(drop=True)


def check_anchors(df: pd.DataFrame, cfg: dict, published: dict) -> None:
    """Seasonal naive recomputed here equals the published WAPE at every origin. Raises otherwise."""
    freq = cfg["data"].get("resample_freq", "MS")
    for w in WINDOWS:
        train, test = window_frames(df, cfg, w)
        sn = benchmarks.seasonal_naive_forecast(train, test, freq)
        got = score_window(df, cfg, w, sn, "SeasonalNaive")["wape"]
        want = published[(w["id"], "SeasonalNaive")]["wape"]
        if got != want:
            raise RuntimeError(f"{w['id']}: seasonal naive {got} here vs {want} in backtest_windows.json; "
                               f"the data or scoring differs from the published backtest")


# ── The run ────────────────────────────────────────────────────────────────────

def run(df: pd.DataFrame, cfg: dict, store_path: str) -> dict:
    check_windows(WINDOWS, cfg)
    backtest = json.loads((DATA / "backtest_windows.json").read_text(encoding="utf-8"))
    published = {(r["window"], r["model"]): r for r in backtest["rows"]}
    sig = json.loads(SIGNIFICANCE_JSON.read_text(encoding="utf-8"))
    persistence = {o["window"]: o["persistence_wape_pct"] for o in sig["baselines_by_origin"]}
    # SARIMA-vs-ETS station counts from the station-level tests, to check the counts computed here.
    sig_counts = {t["window"]: t["station_level"]["sarima_better"] for t in sig.get("tests_by_window", [])
                  if t["comparison"] == "SARIMA vs ETS"}
    check_anchors(df, cfg, published)

    chosen, tuning = select_config(df, cfg)
    log.info("chosen on %s: %s", TUNING_WINDOW, chosen["name"])

    origins, test_rows = [], None
    for w in WINDOWS:
        preds, failures, conv = forecast_window(df, cfg, w, chosen)
        s = score_window(df, cfg, w, preds)
        train, _ = window_frames(df, cfg, w)
        entry = {
            "window": w["id"], "origin": w["fit_through"][:7], "months": f"{w['first_month']} to {w['last_month']}",
            "role": "tuning (configuration chosen here)" if w["id"] == TUNING_WINDOW
                    else ("test (published holdout)" if w["id"] == PUBLISHED_WINDOW else "untuned"),
            "training_months": int(train.groupby("station_id").size().min()),
            "n": s["n"],
            "ets_wape_pct": s["wape"],
            "sarima_wape_pct": published[(w["id"], "SARIMA")]["wape"],
            "seasonal_naive_wape_pct": published[(w["id"], "SeasonalNaive")]["wape"],
            "persistence_wape_pct": persistence[w["id"]],
            "fit_failures": len(failures),
            "failures": failures,
            "convergence_warning_stations": conv,
        }
        if w["id"] == PUBLISHED_WINDOW:
            rows = _test_rows(df, cfg, w, preds)
            sarima_check = round(significance.wape(rows["actual"], rows["SARIMA"]), 2)
            if sarima_check != entry["sarima_wape_pct"]:
                raise RuntimeError(f"SARIMA test WAPE {sarima_check} from forecasts_sarima.json "
                                   f"vs {entry['sarima_wape_pct']} published")
            per = {m: significance.station_wape(rows, m) for m in ("SARIMA", "SeasonalNaive", LABEL)}
            sn_wins = int((per["SARIMA"] < per["SeasonalNaive"]).sum())
            if sn_wins != published[(w["id"], "SeasonalNaive")]["stations_sarima_beats"]:
                raise RuntimeError(f"SARIMA beats seasonal naive at {sn_wins} stations here vs "
                                   f"{published[(w['id'], 'SeasonalNaive')]['stations_sarima_beats']} published")
            entry["stations_sarima_beats_ets"] = int((per["SARIMA"] < per[LABEL]).sum())
            entry["stations_ets_beats_sarima"] = int((per[LABEL] < per["SARIMA"]).sum())
            entry["stations_sarima_beats_ets_source"] = (
                "computed from website/data/forecasts_sarima.json (SARIMA's saved per-row test forecasts)")
            test_rows = rows
            origins.append(entry)
            continue
        # Earlier windows: SARIMA's per-row forecasts saved by scripts/window_forecasts.py, if present.
        sarima_saved = saved_window_forecasts(w["id"], "SARIMA")
        if sarima_saved is not None:
            rows = window_rows(df, cfg, w, preds, LABEL, [sarima_saved])
            per = {m: significance.station_wape(rows, m) for m in ("SARIMA", LABEL)}
            entry["stations_sarima_beats_ets"] = int((per["SARIMA"] < per[LABEL]).sum())
            entry["stations_ets_beats_sarima"] = int((per[LABEL] < per["SARIMA"]).sum())
            if w["id"] in sig_counts and entry["stations_sarima_beats_ets"] != sig_counts[w["id"]]:
                raise RuntimeError(f"{w['id']}: SARIMA beats ETS at {entry['stations_sarima_beats_ets']} stations "
                                   f"here vs {sig_counts[w['id']]} in docs/significance.json")
            entry["stations_sarima_beats_ets_source"] = (
                "computed from docs/window_forecasts.csv (SARIMA's saved per-row forecasts at this origin)")
        else:
            entry["stations_sarima_beats_ets"] = None
            entry["stations_ets_beats_sarima"] = None
            entry["stations_sarima_beats_ets_source"] = (
                "not available: SARIMA's per-row forecasts are saved for the test window only "
                "(evaluation/outputs/backtest_windows/ is not committed), and SARIMA is not refit here")
        origins.append(entry)

    for t in tuning:
        t["tuning_wape_unrounded"] = round(t["tuning_wape_unrounded"], 4)

    import statsmodels
    return {
        "generated_by": "scripts/ets_baseline.py",
        "command": COMMAND,
        "inputs": [store_path, "configs/model.yaml", "website/data/backtest_windows.json",
                   "website/data/forecasts_sarima.json", "website/data/forecasts_seasonal_naive.json",
                   "docs/significance.json"],
        "model": {
            "library": f"statsmodels {statsmodels.__version__} ExponentialSmoothing",
            "per_station": True,
            "seasonal_periods": SEASONAL_PERIODS,
            "initialization_method": INITIALIZATION,
            "fit": "default .fit() (maximum likelihood, brute-force start)",
            "training_rows": "data.train_start (2022-01-01) through the origin, as backtest_windows.window_frames",
            "horizon_months": int(cfg["data"]["forecast_horizon_steps"]),
            "stations": 50,
            "band": "none: p10 = p90 = p50, so ETS coverage is not reported",
        },
        "definitions": {
            "wape": ("sum |max(p50, 0) - actual| / sum actual * 100, pooled over the window's 300 "
                     "station-months (evaluation.metrics.wape via backtest_windows.score_model)"),
            "stations_sarima_beats_ets": "stations where SARIMA's own six-month WAPE is lower than ETS's",
            "sarima_wape_pct, seasonal_naive_wape_pct": "website/data/backtest_windows.json",
            "persistence_wape_pct": "docs/significance.json (last observed month carried forward)",
        },
        "selection": {
            "rule": (f"fit every candidate at the {TUNING_WINDOW} origin (2024-06) and score it on Jul-Dec 2024 "
                     "only; lowest pooled WAPE wins, ties to the earlier candidate. 2025 months never enter "
                     "the choice."),
            "tuning_window": TUNING_WINDOW,
            "candidates": tuning,
            "chosen": chosen["name"],
        },
        "fallback": {
            "rule": (f"a station's fit fails if it raises, or its forecast is non-finite, not positive, or above "
                     f"{FALLBACK_MAX_RATIO:g}x the station's largest training month; that station gets the "
                     "seasonal-naive forecast (benchmarks.seasonal_naive_forecast). Convergence warnings are "
                     "counted but do not trigger the fallback."),
        },
        "by_origin": origins,
        "anchors": [
            "seasonal naive recomputed through window_frames + score_model equals backtest_windows.json at all three origins",
            "SARIMA test WAPE from forecasts_sarima.json equals backtest_windows.json (2025-H2)",
            "SARIMA station wins against seasonal naive on 2025-H2 equal backtest_windows.json",
        ],
        "test_window_forecasts": [
            {"station_id": r.station_id, "month": r.month, "actual": round(float(r.actual), 2),
             "p50": round(float(r.ETS), 2), "fallback": bool(r.fallback)}
            for r in test_rows.itertuples(index=False)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="ETS baseline at the three forecast origins")
    parser.add_argument("--feature-store", type=Path, default=None,
                        help="default: the enriched store if present, else the committed one (as backtest_windows.py)")
    parser.add_argument("--out", type=Path, default=OUT)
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

    result = run(df, cfg, str(path))
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for c in result["selection"]["candidates"]:
        print(f"tuning {c['name']}: {c['tuning_wape']:.2f}% ({c['fit_failures']} fallbacks, "
              f"{len(c['convergence_warning_stations'])} convergence warnings)")
    print(f"chosen: {result['selection']['chosen']}")
    for o in result["by_origin"]:
        beats = o["stations_sarima_beats_ets"]
        print(f"{o['window']} (origin {o['origin']}): ETS {o['ets_wape_pct']:.2f}%, SARIMA {o['sarima_wape_pct']:.2f}%, "
              f"seasonal naive {o['seasonal_naive_wape_pct']:.2f}%, persistence {o['persistence_wape_pct']:.2f}%; "
              f"SARIMA beats ETS at {beats if beats is not None else 'n/a'} stations; "
              f"{o['fit_failures']} fit failures, {len(o['convergence_warning_stations'])} convergence warnings")
    print(f"wrote {args.out} in {time.perf_counter() - start:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
