#!/usr/bin/env python3
"""Experiment E001: does the yearly pattern matter? Seasonal naive vs persistence.

Same data, split, metric and procedure for both runs. The only change is the baseline rule:
  seasonal_naive : each test month = the same station's value 12 months earlier
  persistence    : each test month = the station's last observed month (the forecast origin)

Protocol (configs/model.yaml): forecast origin = val_end (2025-06-30). The six test months
(July-December 2025) are forecast for all 50 stations = 300 station-months. Primary metric:
pooled WAPE in percent (lower is better). Also reported: MAE, bias, and the median WAPE across
stations.

Run from the repository root:
    uv run python scripts/baseline_experiment.py            # reproduce; touches no tracked log
    uv run python scripts/baseline_experiment.py --record   # also log the run
Writes experiments/E001-baseline-rule/{predictions.csv, per_station.csv, per_station_wape.png}.
With --record it also appends two rows (one per rule) to experiments/records.csv; without it
records.csv is left alone, so reproducing the experiment does not change the tracked snapshot.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

STORE = Path("data/processed/feature_store.parquet")
MODEL_CFG = Path("configs/model.yaml")
LOCK = Path("uv.lock")
OUT = Path("experiments/E001-baseline-rule")
RECORDS = Path("experiments/records.csv")
EXPERIMENT_ID = "E001"
COMMAND = "uv run python scripts/baseline_experiment.py"
# The published leaderboard's seasonal-naive score on the same split (README, docs/results.md).
PUBLISHED_SEASONAL_NAIVE = {"wape_pct": 10.75, "mae": 10333, "n": 300}
RECORD_FIELDS = ["experiment_id", "run_id", "timestamp_utc", "git_commit", "git_dirty", "command",
                 "data_sha256", "split_id", "config", "seed", "environment", "metric", "value",
                 "unit", "n", "mae", "bias_pct", "median_station_wape_pct", "warnings",
                 "ai_assistance"]


def wape(actual, forecast) -> float:
    """Pooled weighted absolute percentage error, in percent: sum|f - a| / sum|a| * 100."""
    a = np.asarray(actual, dtype=float)
    f = np.asarray(forecast, dtype=float)
    if a.shape != f.shape or a.size == 0:
        raise ValueError("actual and forecast must be non-empty and the same shape")
    if not (np.isfinite(a).all() and np.isfinite(f).all()):
        raise ValueError("actual and forecast must be finite")
    total = np.abs(a).sum()
    if total == 0:
        raise ValueError("WAPE is undefined when the actual total is 0")
    return float(np.abs(f - a).sum() / total * 100)


def history_until(store: pd.DataFrame, origin: pd.Timestamp) -> pd.DataFrame:
    """Rows a forecast made at `origin` may use: nothing after it."""
    return store[store["period"] <= origin]


def seasonal_naive(history: pd.DataFrame, months: list[pd.Timestamp]) -> pd.DataFrame:
    """Each target month = the same station's value 12 months earlier."""
    last_year = history.set_index(["station_id", "period"])["ridership"]
    rows = []
    for station in sorted(history["station_id"].unique()):
        for m in months:
            key = (station, m - pd.DateOffset(years=1))
            if key not in last_year.index:
                raise ValueError(f"no value 12 months before {m:%Y-%m} for {station}")
            rows.append((station, m, float(last_year[key])))
    return pd.DataFrame(rows, columns=["station_id", "period", "forecast"])


def persistence(history: pd.DataFrame, months: list[pd.Timestamp]) -> pd.DataFrame:
    """Each target month = the station's last observed month."""
    last = history.sort_values("period").groupby("station_id").tail(1).set_index("station_id")["ridership"]
    rows = [(s, m, float(last[s])) for s in sorted(last.index) for m in months]
    return pd.DataFrame(rows, columns=["station_id", "period", "forecast"])


RULES = {"seasonal_naive": seasonal_naive, "persistence": persistence}


def evaluate(store: pd.DataFrame, split: dict) -> tuple[pd.DataFrame, dict]:
    origin = pd.Timestamp(split["val_end"])
    test_end = pd.Timestamp(split["test_end"])
    months = sorted(store.loc[(store["period"] > origin) & (store["period"] <= test_end), "period"].unique())
    actual = store[store["period"].isin(months)][["station_id", "period", "ridership"]]
    history = history_until(store, origin)
    preds = actual.rename(columns={"ridership": "actual"})
    for name, rule in RULES.items():
        preds = preds.merge(rule(history, months).rename(columns={"forecast": name}),
                            on=["station_id", "period"], how="left", validate="one_to_one")
    if preds[list(RULES)].isna().any().any():
        raise ValueError("a test station-month has no forecast")
    preds = preds.sort_values(["station_id", "period"]).reset_index(drop=True)
    results = {}
    for name in RULES:
        per = preds.groupby("station_id").apply(lambda g: wape(g["actual"], g[name]), include_groups=False)
        results[name] = {
            "wape_pct": wape(preds["actual"], preds[name]),
            "mae": float((preds[name] - preds["actual"]).abs().mean()),
            "bias_pct": float((preds[name].sum() - preds["actual"].sum()) / preds["actual"].sum() * 100),
            "median_station_wape_pct": float(per.median()),
            "n": len(preds),
        }
    return preds, results


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> str | None:
    """Git output, or None outside a git checkout (for example an unzipped submission)."""
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def code_version() -> tuple[str, str]:
    """(commit, dirty flag). Outside git, the commit comes from SNAPSHOT.txt if present."""
    commit = _git("rev-parse", "HEAD")
    if commit is not None:
        dirty = _git("status", "--porcelain", "--", "scripts", "configs", "data")
        return commit, str(bool(dirty))
    snap = Path("SNAPSHOT.txt")
    if snap.exists():
        for line in snap.read_text().splitlines():
            if line.startswith("Commit:"):
                return line.split(":", 1)[1].strip() + " (from SNAPSHOT.txt)", "unknown"
    return "unknown (not a git checkout)", "unknown"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="E001: seasonal naive vs persistence")
    parser.add_argument("--record", action="store_true",
                        help=f"append this run's two rows to {RECORDS} (off by default, so a "
                             "reproduction leaves the tracked log unchanged)")
    args = parser.parse_args(argv)
    cfg_text = MODEL_CFG.read_text()
    split = yaml.safe_load(cfg_text)["data"]
    store = pd.read_parquet(STORE)
    preds, results = evaluate(store, split)

    warnings = []
    sn = results["seasonal_naive"]
    if (abs(sn["wape_pct"] - PUBLISHED_SEASONAL_NAIVE["wape_pct"]) > 0.005
            or abs(sn["mae"] - PUBLISHED_SEASONAL_NAIVE["mae"]) > 0.5 or sn["n"] != PUBLISHED_SEASONAL_NAIVE["n"]):
        warnings.append(f"seasonal naive does not match the published leaderboard {PUBLISHED_SEASONAL_NAIVE}; "
                        "inspect the setup before using these numbers")

    OUT.mkdir(parents=True, exist_ok=True)
    out = preds.assign(period=preds["period"].dt.strftime("%Y-%m"))
    out.to_csv(OUT / "predictions.csv", index=False, float_format="%.1f")
    per = preds.groupby("station_id").apply(
        lambda g: pd.Series({r: wape(g["actual"], g[r]) for r in RULES}), include_groups=False)
    per.round(3).to_csv(OUT / "per_station.csv")
    _figure(per, len(preds))

    if args.record:
        _append_records(results, warnings, preds, cfg_text, split)
    print(json.dumps({k: {m: round(v, 3) for m, v in r.items()} for k, r in results.items()}, indent=1))
    for wmsg in warnings:
        print("WARNING:", wmsg, file=sys.stderr)


def _append_records(results: dict, warnings: list[str], preds: pd.DataFrame, cfg_text: str,
                    split: dict) -> None:
    """Append one row per rule to RECORDS (only with --record)."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    split_id = (f"configs/model.yaml sha256:{hashlib.sha256(cfg_text.encode()).hexdigest()[:12]} "
                f"origin={split['val_end']} test={preds['period'].min():%Y-%m}..{preds['period'].max():%Y-%m}")
    env = (f"python {platform.python_version()}; uv.lock sha256:{_sha256(LOCK)[:12]}"
           if LOCK.exists() else f"python {platform.python_version()}; requirements-lock.txt")
    commit, dirty = code_version()
    new = not RECORDS.exists()
    with RECORDS.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=RECORD_FIELDS)
        if new:
            w.writeheader()
        for rule, r in results.items():
            w.writerow({
                "experiment_id": EXPERIMENT_ID, "run_id": f"{EXPERIMENT_ID}-{rule}-{stamp}",
                "timestamp_utc": stamp, "git_commit": commit, "git_dirty": dirty,
                "command": f"{COMMAND} --record", "data_sha256": _sha256(STORE), "split_id": split_id,
                "config": json.dumps({"rule": rule, "horizon_months": 6}), "seed": "none (deterministic)",
                "environment": env, "metric": "WAPE (pooled)", "value": round(r["wape_pct"], 4),
                "unit": "percent of actual trips; 50 stations x 6 months", "n": r["n"],
                "mae": round(r["mae"], 1), "bias_pct": round(r["bias_pct"], 3),
                "median_station_wape_pct": round(r["median_station_wape_pct"], 3),
                "warnings": "; ".join(warnings) or "none",
                "ai_assistance": "code drafted by Claude; checked by known-answer and split tests, "
                                 "and against the published seasonal-naive score",
            })


def _figure(per: pd.DataFrame, n: int) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    order = per.sort_values("seasonal_naive").index
    fig, ax = plt.subplots(figsize=(10, 4))
    x = np.arange(len(order))
    ax.bar(x - 0.2, per.loc[order, "seasonal_naive"], 0.4, label="Seasonal naive")
    ax.bar(x + 0.2, per.loc[order, "persistence"], 0.4, label="Persistence")
    ax.set_xticks(x, order, rotation=90, fontsize=7)
    ax.set(title="E001: WAPE by station, test months July-December 2025",
           xlabel="Station code", ylabel="WAPE (% of actual trips)")
    ax.legend()
    ax.text(0.01, 0.95, f"n = {n} station-months; forecast origin 2025-06-30",
            transform=ax.transAxes, va="top", fontsize=8)
    fig.tight_layout()
    fig.savefig(OUT / "per_station_wape.png", dpi=120)
    plt.close(fig)


if __name__ == "__main__":
    main()
