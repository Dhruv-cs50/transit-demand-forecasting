#!/usr/bin/env python3
"""Freeze the deployed API's default Jan-Jun 2026 SARIMA forecast, with a SHA-256 hash.

The API (machine_learning_files/api.py) refits SARIMA on every /forecast request, so
the forecast it serves is never stored. This script calls the API's own forecast
function, _run_forecast(), for every station with the API's defaults (no as_of: history
from data.train_start 2022-01 through the store's last month, 2025-12; six months
ahead; SARIMA (0,1,1)(0,1,1,12)) and writes the result, so it can be scored honestly
later. It was scored on Dec 9, 2026 by scripts/score_frozen_2026.py (4.21% WAPE).

It reads the committed feature store (data/processed/feature_store.parquet), never the
cloud store (it refuses to run with SERVING_STORE_DIR set). The publish gate keeps the cloud store's
ridership exactly equal to the committed one.

The output is byte-for-byte deterministic for a given environment: keys sorted, stations
sorted, values rounded to 2 decimals, and created_at given on the command line rather
than read from the clock. `code_commit` is the last commit that changed any input of the
forecast (FORECAST_INPUTS), so later commits that leave those files alone do not change
the file; the script refuses to run while any of them has uncommitted changes. Outside a
git checkout (an unzipped `git archive`) it skips that check and reuses the commit the
committed file records (see commit_without_git), so the rebuild matches the shipped hash.

Run from the repository root:
    uv run python scripts/freeze_forecast.py --created-at 2026-12-09T05:52:20Z
Writes forecasts/frozen/bart_2026H1_sarima.json and its .sha256 (sha256sum format).

Score it once the 2026 months are in the store:
    uv run python scripts/freeze_forecast.py --score data/processed/feature_store.parquet
checks the hash, then prints WAPE and P10-P90 coverage over the station-months present.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT_DIR = REPO / "forecasts" / "frozen"
OUT_JSON = OUT_DIR / "bart_2026H1_sarima.json"
OUT_SHA = OUT_DIR / "bart_2026H1_sarima.json.sha256"
STORE = Path("data/processed/feature_store.parquet")

# Every file whose content decides the forecast the API serves.
FORECAST_INPUTS = [
    "machine_learning_files/api.py",
    "models/baselines/arima.py",
    "evaluation/calibration.py",
    "configs/model.yaml",
    "data/processed/feature_store.parquet",
]

EXPECTED_LAST_MONTH = "2025-12"
EXPECTED_MONTHS = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
EXPECTED_STATIONS = 50
HORIZON = 6
DECIMALS = 2


# Written into the submitted ZIP (a `git archive`, so no .git) beside README.md; its
# "Commit:" line names the packaged commit. scripts/baseline_experiment.py reads it too.
SNAPSHOT = REPO / "SNAPSHOT.txt"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True, text=True).stdout.strip()


def in_git_checkout() -> bool:
    """True if REPO is the top of a git checkout.

    False for an unzipped `git archive`, including one unpacked inside some other
    repository: that repository's git would report our files as untracked."""
    try:
        top = _git("rev-parse", "--show-toplevel")
    except (OSError, subprocess.CalledProcessError):  # git missing, or not a repository
        return False
    return Path(top).resolve() == REPO.resolve()


def commit_without_git() -> tuple[str, str]:
    """(code_commit, where it came from) for a run outside git, where the last commit
    that changed an input cannot be looked up. In order of preference:
      1. the commit the committed frozen file already records, if that file was built
         from this same feature store: a rebuild from the ZIP is then byte-identical to
         it, so the shipped .sha256 still checks;
      2. the commit named in SNAPSHOT.txt (the packaged commit, not necessarily the last
         one that changed an input);
      3. "unknown"."""
    if OUT_JSON.exists():
        meta = json.loads(OUT_JSON.read_text())["metadata"]
        store_sha = hashlib.sha256((REPO / STORE).read_bytes()).hexdigest()
        if meta["feature_store"]["sha256"] == store_sha:
            return meta["code_commit"], f"the committed {OUT_JSON.name}"
    if SNAPSHOT.exists():
        for line in SNAPSHOT.read_text().splitlines():
            if line.strip().startswith("Commit:"):
                return line.split(":", 1)[1].strip(), SNAPSHOT.name
    return "unknown", "nowhere: no frozen file or SNAPSHOT.txt"


def inputs_commit() -> str:
    """The last commit that changed any forecast input. Raises if one is dirty.

    Outside a git checkout neither can be checked: say so, and use commit_without_git()."""
    if not in_git_checkout():
        commit, source = commit_without_git()
        print("Not a git checkout: skipped the check for uncommitted forecast inputs. "
              f"code_commit {commit} is from {source}.", file=sys.stderr)
        return commit
    dirty = _git("status", "--porcelain", "--", *FORECAST_INPUTS)
    if dirty:
        raise SystemExit(f"Forecast inputs have uncommitted changes; commit or revert them first:\n{dirty}")
    return _git("log", "-1", "--format=%H", "--", *FORECAST_INPUTS)


def _utc_iso(value: str) -> str:
    """ISO-8601 time -> 'YYYY-MM-DDTHH:MM:SSZ'. A time with no offset is refused."""
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        raise argparse.ArgumentTypeError(f"--created-at needs a UTC offset or 'Z': {value!r}")
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _round(value):
    return None if value is None else round(float(value), DECIMALS)


def build_payload(stations: list[str] | None, created_at: str, code_commit: str) -> dict:
    """The API's default forecast for `stations` (None: every station), as a JSON-ready dict."""
    import pandas as pd
    import statsmodels

    os.chdir(REPO)  # api.py reads configs/ and data/ by relative path
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    # Importing api.py logs "FastAPI not installed — run: pip install ..." when FastAPI is
    # missing (it is not in the main environment). This script never starts the web server; it
    # only calls api.py's forecast functions, so that hint is noise here. Drop that one message,
    # before the import, for this process only; api.py and its other warnings are unchanged.
    import logging
    logging.getLogger("machine_learning_files.api").addFilter(
        lambda record: not record.getMessage().startswith("FastAPI not installed"))
    import machine_learning_files.api as api

    # Serve from the committed store, never a cloud copy or a store cached earlier in
    # this process: without SERVING_STORE_DIR the API never reloads what is installed.
    if os.environ.get("SERVING_STORE_DIR"):
        raise SystemExit("Unset SERVING_STORE_DIR: the frozen forecast uses the committed store.")
    with api._store_lock:
        api._install_store(*api._load_baked_store())
    store_sha = hashlib.sha256((REPO / STORE).read_bytes()).hexdigest()
    if api._store_info["sha256"] != store_sha:
        raise SystemExit(f"API loaded store {api._store_info['sha256']}, expected {store_sha}")

    cfg = api._get_config()
    store = api.get_feature_store()
    last_month = store["timestamp"].max().strftime("%Y-%m")
    if last_month != EXPECTED_LAST_MONTH:
        raise SystemExit(f"Feature store ends {last_month}, expected {EXPECTED_LAST_MONTH}: "
                         "this script freezes the forecast made from data through Dec 2025.")
    all_stations = sorted(store["station_id"].unique().tolist())
    if stations is None:
        stations = all_stations
        if len(stations) != EXPECTED_STATIONS:
            raise SystemExit(f"Feature store has {len(stations)} stations, expected {EXPECTED_STATIONS}")

    forecasts: dict[str, dict] = {}
    plan = None
    for station in sorted(stations):
        rows, plan = api._run_forecast(station, HORIZON, None)
        months = [pd.Timestamp(r["timestamp"]).strftime("%Y-%m") for r in rows]
        if months != EXPECTED_MONTHS:
            raise SystemExit(f"{station}: forecast months {months}, expected {EXPECTED_MONTHS}")
        forecasts[station] = {
            m: {"p10": _round(r["p10"]), "p50": _round(r["p50"]), "p90": _round(r["p90"])}
            for m, r in zip(months, rows)
        }

    return {
        "metadata": {
            # This text is part of the frozen, hashed file, so it is kept as frozen. More precisely:
            # frozen from data through Dec 2025, before the 2026 workbooks entered the project
            # (BART had already published some 2026 months).
            "description": ("The forecast the deployed API serves by default (POST /forecast with no "
                            "as_of), frozen before any 2026 actual was available."),
            "model": api._model_name(),
            "model_order": {"order": [0, 1, 1], "seasonal_order": [0, 1, 1, 12]},
            "code_commit": code_commit,
            "code_commit_note": "last commit that changed any file in forecast_inputs",
            "forecast_inputs": FORECAST_INPUTS,
            "created_at": created_at,
            "data_last_month": last_month,
            "history": {"first_month": pd.Timestamp(cfg["data"]["train_start"]).strftime("%Y-%m"),
                        "last_month": last_month},
            "forecast_months": EXPECTED_MONTHS,
            "horizon_months": HORIZON,
            "n_stations": len(forecasts),
            "feature_store": {"path": str(STORE), "sha256": store_sha},
            "interval": {
                "calibrated": plan["calibrated"],
                "method": plan["method"],
                "nominal_level": plan["level"],
                "label": plan["label"],
                "description": plan["description"],
            },
            "values": f"monthly trips entering each station (Total Trips summed over destinations); rounded to {DECIMALS} decimals; null = no finite value",
            "python_version": platform.python_version(),
            "statsmodels_version": statsmodels.__version__,
            "environment_note": ("The live API runs Python 3.11 / statsmodels 0.14.4 on linux/amd64; its "
                                 "values agree with these to about 1e-7 relative."),
            "reproduce": f"uv run python scripts/freeze_forecast.py --created-at {created_at}",
        },
        "forecasts": forecasts,
    }


def render(payload: dict) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def sha256_line(data: bytes, name: str = OUT_JSON.name) -> str:
    """One line in `sha256sum` / `shasum -a 256` format."""
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n"


def verify(json_path: Path = OUT_JSON, sha_path: Path = OUT_SHA) -> str:
    """The hash in sha_path, after checking it matches json_path's bytes."""
    expected, name = sha_path.read_text().split()
    if name != json_path.name:
        raise SystemExit(f"{sha_path.name} names {name}, not {json_path.name}")
    actual = hashlib.sha256(json_path.read_bytes()).hexdigest()
    if actual != expected:
        raise SystemExit(f"{json_path.name} hashes to {actual}, {sha_path.name} says {expected}")
    return actual


def score(payload: dict, actuals) -> dict:
    """WAPE of P50 and P10-P90 coverage over the frozen station-months found in `actuals`
    (a frame with timestamp, station_id, ridership)."""
    import pandas as pd

    act = actuals.assign(month=pd.to_datetime(actuals["timestamp"]).dt.strftime("%Y-%m"))
    act = act.set_index(["station_id", "month"])["ridership"]
    abs_err = total = covered = n = 0.0
    for station, months in payload["forecasts"].items():
        for month, q in months.items():
            if (station, month) not in act.index:
                continue
            y = float(act.loc[(station, month)])
            abs_err += abs(y - q["p50"])
            total += y
            covered += q["p10"] is not None and q["p90"] is not None and q["p10"] <= y <= q["p90"]
            n += 1
    if not n:
        return {"n": 0}
    return {"n": int(n), "wape_pct": round(100 * abs_err / total, 2),
            "coverage_pct": round(100 * covered / n, 1)}


def main() -> None:
    # One BLAS thread, as the API image sets (before numpy loads): steadier sums, less memory.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--created-at", type=_utc_iso,
                        help="ISO-8601 UTC time written as metadata.created_at (fixed, so reruns are identical)")
    parser.add_argument("--score", type=Path, metavar="STORE",
                        help="verify the frozen file's hash, then score it against this feature store")
    args = parser.parse_args()

    if args.score:
        import pandas as pd
        print(f"sha256 OK: {verify()}")
        print(json.dumps(score(json.loads(OUT_JSON.read_text()), pd.read_parquet(args.score))))
        return
    if not args.created_at:
        parser.error("--created-at is required to freeze (or pass --score STORE)")

    data = render(build_payload(None, args.created_at, inputs_commit()))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_bytes(data)
    OUT_SHA.write_text(sha256_line(data))
    print(sha256_line(data), end="")


if __name__ == "__main__":
    main()
