"""Score the station method against the past-average baseline, and decide which one ships.

The ship rule (`ship_rule` in configs/crowding.yaml) was fixed before any results existed.
The station method ships only if all three of its rules hold:

1. Its pooled comparison WAPE is at least `min_improvement` (5%) lower than the baseline's.
2. It wins at least `min_wins` of the comparison months. A tie is not a win.
3. Its pooled test WAPE is no higher than the baseline's.

Otherwise the baseline ships. WAPEs are pooled: absolute errors and actuals are added up
over all months, never averaged by month. The only allowance is for floating-point
rounding, and it is relative: 1e-12 of the value compared against.

Section actuals are reconstructed from trips through the schedule. Nobody measured them.
Reports also say how often the forecast's crowding label matches the reconstructed
actual's label, over the same cells, with thresholds from each month's own cutoff.

This file also has the guards that keep stage reports fixed once written, the
evaluation periods, the three stages, the replay and the command line:

    python -m crowding.evaluate {selection,comparison,test} --data ROOT --network PATH \
        --out evaluation/outputs/crowding [--workers 4] [--config configs/crowding.yaml]
    python -m crowding.evaluate replay --target 2026-12 --cutoff 2026-10-31 --data ROOT \
        --network PATH --method configs/crowding_method.json --out PATH

The stages run once each, in order: `selection` chooses the settings, `comparison`
checks rules 1 and 2, and `test` checks rule 3 and writes the method file. Each one
needs the earlier reports committed, and none can overwrite its report.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import math
import os
import subprocess
import sys
import traceback
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import yaml

from crowding import sections as section_methods
from crowding import stations as station_methods
from crowding import table as crowding_table
from crowding.contract import (
    cutoff_for,
    day_type,
    is_sunday_service,
    load_config,
    month_days,
    other_holidays,
    require_confirmed,
)
from crowding.network import FIRST_HOUR, LAST_HOUR, Network, load_network
from crowding.sections import NoShares
from crowding.source import DATE_DTYPE, History
from crowding.stations import FitFailed, StationSpec

# Relative allowance for floating-point rounding in the ship rule.
ROUNDING = 1e-12
STAGES = ("selection", "comparison", "test")
# The last day of the test period. All actuals are read up to here, never later.
ACTUALS_CUTOFF = date(2026, 10, 31)

_CELL = ["service_date", "section", "service_hour"]
_STATION_DAY = ["service_date", "station"]
_OD = ["month", "day_type", "origin", "destination", "service_hour"]
_MONTH_COLUMNS = ["month", "abs_err_model", "abs_err_baseline", "actual"]
# The code that `code_identity` checks.
_CODE = ("crowding", "configs/crowding.yaml")


# --- Reading inputs ----------------------------------------------------------


def _read_days(column: pd.Series) -> pd.DatetimeIndex:
    days = pd.DatetimeIndex(column).astype(DATE_DTYPE)
    if (days != days.normalize()).any():   # this also catches missing dates
        raise ValueError("every service_date must be a date with no time of day")
    return days


def _read_amounts(column: pd.Series, name: str) -> np.ndarray:
    amounts = column.to_numpy(dtype="float64", na_value=np.nan)
    if not (np.isfinite(amounts) & (amounts >= 0)).all():
        raise ValueError(f"{name} must be finite and not negative")
    return amounts


def _read_hours(column: pd.Series) -> np.ndarray:
    hours = column.to_numpy(dtype="float64", na_value=np.nan)
    if not np.isin(hours, np.arange(FIRST_HOUR, LAST_HOUR + 1)).all():
        raise ValueError(f"service_hour must be a whole number from {FIRST_HOUR} to {LAST_HOUR}")
    return hours.astype("int64")


def _read_text(column: pd.Series, name: str) -> pd.Index:
    if column.isna().any():
        raise ValueError(f"{name} has a missing value")
    return pd.Index(column).astype("str")


def _check_unique(frame: pd.DataFrame, keys: list[str], name: str) -> None:
    if frame.duplicated(keys).any():
        raise ValueError(f"{name} has a repeated {', '.join(keys)}")


def _read_sections(frame: pd.DataFrame, name: str) -> pd.DataFrame:
    """Section riders, checked: `service_date, section, service_hour, riders`."""
    cells = pd.DataFrame({
        "service_date": _read_days(frame["service_date"]),
        "section": _read_text(frame["section"], f"{name} section"),
        "service_hour": _read_hours(frame["service_hour"]),
        "riders": _read_amounts(frame["riders"], f"{name} riders")})
    _check_unique(cells, _CELL, name)
    return cells


def _read_station_days(frame: pd.DataFrame, name: str) -> pd.DataFrame:
    rows = pd.DataFrame({
        "service_date": _read_days(frame["service_date"]),
        "station": _read_text(frame["station"], f"{name} station"),
        "riders": _read_amounts(frame["riders"], f"{name} riders")})
    _check_unique(rows, _STATION_DAY, name)
    return rows


def _day_info(days: pd.DatetimeIndex, cfg: dict) -> pd.DataFrame:
    """`service_date, day_type, holiday` for each distinct date, worked out once each."""
    unique = pd.DatetimeIndex(days.unique()).sort_values()
    if not len(unique):
        return pd.DataFrame({"service_date": pd.DatetimeIndex([], dtype=DATE_DTYPE),
                             "day_type": pd.Index([], dtype="str"),
                             "holiday": np.array([], dtype=bool)})
    dates = [stamp.date() for stamp in unique]
    others = other_holidays(dates[0], dates[-1], cfg)
    return pd.DataFrame({
        "service_date": unique,
        "day_type": pd.Index([day_type(d, cfg) for d in dates], dtype="str"),
        "holiday": np.array([is_sunday_service(d, cfg) or d in others for d in dates],
                            dtype=bool)})


def _operating_cells(network: Network, kinds: list[str]) -> pd.DataFrame:
    """`day_type, section, service_hour` for every operating cell of these day types."""
    cells = sorted((kind, section, hour) for kind in kinds
                   for section, hour in network.operating(kind))
    return pd.DataFrame({
        "day_type": pd.Index([c[0] for c in cells], dtype="str"),
        "section": pd.Index([c[1] for c in cells], dtype="str"),
        "service_hour": np.array([c[2] for c in cells], dtype="int64")})


# --- Scoring -----------------------------------------------------------------


def _sum(values: pd.Series | np.ndarray) -> float:
    """An exactly rounded sum, so it never depends on row order."""
    return math.fsum(np.asarray(values, dtype="float64"))


def section_errors(forecast: pd.DataFrame, actual: pd.DataFrame, network: Network,
                   cfg: dict) -> pd.DataFrame:
    """Errors on every operating (section, service hour) of each date, missing as 0.

    Both inputs have `AssignResult.sections` columns. The dates are those in either
    input. Riders outside the operating cells of their date's day type are not scored;
    `outside_share` reports them. Returns `service_date, day_type, holiday, section,
    service_hour, forecast, actual, abs_err`, sorted by date, section and hour.
    `holiday` is True on Sunday-service and other holidays.
    """
    inputs = {"forecast": _read_sections(forecast, "forecast"),
              "actual": _read_sections(actual, "actual")}
    days = pd.DatetimeIndex(pd.concat([cells["service_date"] for cells in inputs.values()]))
    info = _day_info(days, cfg)
    grid = info.merge(_operating_cells(network, sorted(set(info["day_type"]))),
                      on="day_type")
    for name, cells in inputs.items():
        grid = grid.merge(cells.rename(columns={"riders": name}), on=_CELL, how="left")
        grid[name] = grid[name].fillna(0.0)
    grid["abs_err"] = (grid["forecast"] - grid["actual"]).abs()
    columns = ["service_date", "day_type", "holiday", "section", "service_hour",
               "forecast", "actual", "abs_err"]
    return grid[columns].sort_values(_CELL, ignore_index=True)


def outside_share(frame: pd.DataFrame, network: Network, cfg: dict) -> float:
    """The share of all riders in `frame` that fall outside operating cells.

    Use it for the forecast and the reconstructed actual separately. Raises ValueError
    if `frame` has no riders.
    """
    cells = _read_sections(frame, "frame")
    info = _day_info(pd.DatetimeIndex(cells["service_date"]), cfg)
    cells = cells.merge(info[["service_date", "day_type"]], on="service_date")
    inside = _operating_cells(network, sorted(set(info["day_type"]))).assign(inside=True)
    cells = cells.merge(inside, on=["day_type", "section", "service_hour"], how="left")
    total = _sum(cells["riders"])
    if total == 0:
        raise ValueError("no riders, so there is no share")
    return _sum(cells.loc[cells["inside"].isna(), "riders"]) / total


def label_counts(errors: pd.DataFrame, cuts: dict) -> dict:
    """How many cells' forecast level matches the reconstructed actual's level.

    `errors` has `section, forecast, actual`, one row per scored cell (as from
    `section_errors`). `cuts` are `table.thresholds` from the forecast's cutoff, checked
    by `table.read_cuts` exactly as the table checks them. Returns
    `{"matched": int, "cells": int}`. Raises ValueError if a section has no thresholds
    or bad ones.
    """
    sections = pd.Index(errors["section"]).astype("str")
    used = sorted(set(sections))
    low, high = crowding_table.read_cuts(cuts, used)
    position = pd.Index(used).get_indexer(sections)
    levels = [crowding_table.level_codes(_read_amounts(errors[name], name),
                                         low[position], high[position])
              for name in ("forecast", "actual")]
    return {"matched": int((levels[0] == levels[1]).sum()), "cells": len(errors)}


def station_errors(forecast_rows: pd.DataFrame, actual_rows: pd.DataFrame) -> pd.DataFrame:
    """Station-day errors: `service_date, station, forecast, actual, abs_err`.

    Both inputs have `service_date, station, riders` and must cover exactly the same
    station-days.
    """
    forecast = _read_station_days(forecast_rows, "forecast")
    actual = _read_station_days(actual_rows, "actual")
    keys = [pd.MultiIndex.from_frame(rows[_STATION_DAY]) for rows in (forecast, actual)]
    if not keys[0].sort_values().equals(keys[1].sort_values()):
        raise ValueError("the forecast and the actual cover different station-days")
    out = forecast.rename(columns={"riders": "forecast"}).merge(
        actual.rename(columns={"riders": "actual"}), on=_STATION_DAY, validate="one_to_one")
    out["abs_err"] = (out["forecast"] - out["actual"]).abs()
    return out.sort_values(_STATION_DAY, ignore_index=True)


def _od_totals(trips: pd.DataFrame, name: str, kinds: dict) -> pd.DataFrame:
    days = _read_days(trips["service_date"])
    rows = pd.DataFrame({
        "month": days.strftime("%Y-%m"),   # the service date's month, not the calendar's
        "day_type": days.map(kinds).astype("str"),
        "origin": _read_text(trips["origin"], f"{name} origin"),
        "destination": _read_text(trips["destination"], f"{name} destination"),
        "service_hour": _read_hours(trips["service_hour"]),
        "riders": _read_amounts(trips["riders"], f"{name} riders")})
    return rows.groupby(_OD, as_index=False, sort=True)["riders"].sum()


def od_errors(forecast_trips: pd.DataFrame, actual_trips: pd.DataFrame,
              cfg: dict) -> pd.DataFrame:
    """Origin, destination and hour WAPE by month and day type.

    Riders are first added up by (month, day type, origin, destination, service hour),
    with a cell missing from either input counting as 0. Returns `month, day_type,
    abs_err, actual, wape`. Raises ValueError if a group has no actual riders.
    """
    days = pd.DatetimeIndex(pd.concat([_read_days(t["service_date"]).to_series()
                                       for t in (forecast_trips, actual_trips)]))
    info = _day_info(days, cfg)
    kinds = dict(zip(info["service_date"], info["day_type"]))
    cells = _od_totals(forecast_trips, "forecast", kinds).rename(
        columns={"riders": "forecast"}).merge(
        _od_totals(actual_trips, "actual", kinds).rename(columns={"riders": "actual"}),
        on=_OD, how="outer")
    cells[["forecast", "actual"]] = cells[["forecast", "actual"]].fillna(0.0)
    cells["abs_err"] = (cells["forecast"] - cells["actual"]).abs()
    rows = []
    for (month, kind), group in cells.groupby(["month", "day_type"], sort=True):
        abs_err, actual = _sum(group["abs_err"]), _sum(group["actual"])
        if actual == 0:
            raise ValueError(f"no actual riders in {month} {kind}")
        rows.append((month, kind, abs_err, actual, 100.0 * abs_err / actual))
    return pd.DataFrame(rows, columns=["month", "day_type", "abs_err", "actual", "wape"])


def wape(frame: pd.DataFrame) -> float:
    """Pooled WAPE in percent: 100 * sum(abs_err) / sum(actual)."""
    actual = _sum(frame["actual"])
    if actual == 0:
        raise ValueError("actual total is zero")
    return 100.0 * _sum(frame["abs_err"]) / actual


def bias(frame: pd.DataFrame) -> float:
    """Pooled bias in percent: 100 * sum(forecast - actual) / sum(actual)."""
    actual = _sum(frame["actual"])
    if actual == 0:
        raise ValueError("actual total is zero")
    difference = math.fsum(np.concatenate([frame["forecast"].to_numpy(dtype="float64"),
                                           -frame["actual"].to_numpy(dtype="float64")]))
    return 100.0 * difference / actual


def month_totals(frame: pd.DataFrame) -> pd.DataFrame:
    """`month, abs_err, actual`, added up by the month of each service date."""
    months = _read_days(frame["service_date"]).strftime("%Y-%m")
    rows = [(str(month), _sum(group["abs_err"]), _sum(group["actual"]))
            for month, group in frame.groupby(np.asarray(months), sort=True)]
    return pd.DataFrame(rows, columns=["month", "abs_err", "actual"])


def paired_months(model: pd.DataFrame, baseline: pd.DataFrame) -> pd.DataFrame:
    """Join two `month_totals` into a `ship_decision` frame.

    Both are scored against the same actuals, so the months and actuals must match
    exactly. Returns `month, abs_err_model, abs_err_baseline, actual`, sorted by month.
    """
    for totals in (model, baseline):
        _check_unique(totals, ["month"], "month totals")
    if set(model["month"]) != set(baseline["month"]):
        raise ValueError("the model and the baseline cover different months")
    joined = model.merge(baseline, on="month", suffixes=("_model", "_baseline"))
    if not (joined["actual_model"].to_numpy() == joined["actual_baseline"].to_numpy()).all():
        raise ValueError("the model and the baseline have different actuals")
    joined = joined.rename(columns={"actual_model": "actual"})
    return joined[_MONTH_COLUMNS].sort_values("month", ignore_index=True)


# --- The ship rule -----------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    method: Literal["stations", "baseline"]
    rules: dict[str, bool]             # improvement, wins, test
    comparison_wape_model: float
    comparison_wape_baseline: float
    wins: int
    test_wape_model: float
    test_wape_baseline: float


def _check_months(frame: pd.DataFrame, count: int, name: str) -> None:
    if sorted(frame.columns) != sorted(_MONTH_COLUMNS):
        raise ValueError(f"{name} needs exactly the columns {', '.join(_MONTH_COLUMNS)}")
    if len(frame) != count or frame["month"].nunique() != count:
        raise ValueError(f"{name} needs {count} different months, each once")
    values = frame[_MONTH_COLUMNS[1:]].to_numpy(dtype="float64", na_value=np.nan)
    if not (np.isfinite(values) & (values >= 0)).all():
        raise ValueError(f"{name} values must be finite and not negative")
    if _sum(frame["actual"]) == 0:
        raise ValueError(f"{name} has no actual riders")


def _at_most(value: float, limit: float) -> bool:
    """value <= limit, allowing only floating-point rounding relative to the limit."""
    return value <= limit + ROUNDING * max(1.0, abs(limit))


def _pooled(frame: pd.DataFrame, column: str) -> float:
    return 100.0 * _sum(frame[column]) / _sum(frame["actual"])


def _comparison_rules(comparison: pd.DataFrame, rule: dict) -> dict:
    """Rules 1 and 2 on a checked comparison frame, with the numbers they used."""
    model, base = _pooled(comparison, "abs_err_model"), _pooled(comparison, "abs_err_baseline")
    improvement = _at_most(model, (1 - rule["min_improvement"]) * base)
    # A win must beat the baseline by more than rounding, so a tie is never a win.
    wins = sum(
        m < b - ROUNDING * max(1.0, abs(b)) for m, b in zip(
            comparison["abs_err_model"].to_numpy(dtype="float64"),
            comparison["abs_err_baseline"].to_numpy(dtype="float64")))
    return {"rules": {"improvement": bool(improvement), "wins": bool(wins >= rule["min_wins"])},
            "comparison_wape_model": float(model), "comparison_wape_baseline": float(base),
            "wins": int(wins)}


def ship_decision(comparison: pd.DataFrame, test: pd.DataFrame,
                  rule: dict | None = None) -> Decision:
    """Apply the fixed ship rule. Each frame has `month, abs_err_model,
    abs_err_baseline, actual` (see `paired_months`). `rule` defaults to the config's."""
    if rule is None:
        rule = load_config()["ship_rule"]
    _check_months(comparison, rule["comparison_months"], "comparison")
    _check_months(test, rule["test_months"], "test")

    found = _comparison_rules(comparison, rule)
    test_model, test_base = _pooled(test, "abs_err_model"), _pooled(test, "abs_err_baseline")
    rules = {**found["rules"], "test": bool(_at_most(test_model, test_base))}
    return Decision("stations" if all(rules.values()) else "baseline", rules,
                    found["comparison_wape_model"], found["comparison_wape_baseline"],
                    found["wins"], float(test_model), float(test_base))


# --- Report guards -----------------------------------------------------------


def write_report(path: Path, payload: dict) -> str:
    """Write canonical JSON to a new file and return the sha256 of its bytes.

    Raises FileExistsError, changing nothing, if anything is already at `path`,
    including a symlink. The bytes are made before the file is created, so a payload
    that isn't JSON leaves no file.
    """
    return _write_new(path, _report_bytes(payload))


def _report_bytes(payload: dict) -> bytes:
    """Canonical JSON: sorted keys, 2-space indent, a final newline, no NaN."""
    return (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False)
            + "\n").encode("utf-8")


def _write_new(path: Path, content: bytes) -> str:
    """Write `content` to a new file and return its sha256. Never overwrites."""
    with open(path, "xb") as f:
        f.write(content)
    return hashlib.sha256(content).hexdigest()


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    # Without GIT_* settings, git finds the repository from `repo` alone. Pathspecs are
    # literal, so a name with * or ? matches only itself.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_LITERAL_PATHSPECS"] = "1"
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              text=True, env=env, check=False)
    except OSError as e:
        raise RuntimeError(f"cannot run git: {e}") from e


def _top_level(folder: Path) -> Path:
    found = _git(folder, "rev-parse", "--show-toplevel")
    if found.returncode != 0:
        raise RuntimeError(f"{folder} is not in a git repository: {found.stderr.strip()}")
    return Path(found.stdout.strip())


def require_committed(path: Path) -> None:
    """Raise RuntimeError unless `path` is committed, unchanged, in its own repository."""
    if ".." in Path(path).parts:   # abspath would remove it without following links
        raise RuntimeError(f"{path} goes up through ..; give the file's own path")
    path = Path(os.path.abspath(path))
    if not path.is_file():
        raise RuntimeError(f"{path} does not exist")
    # A symlink that sits in any git working tree could lead to another repository's
    # file, even to its top level. Links outside every working tree, like /tmp, are fine.
    for part in [path, *path.parents]:
        if part.is_symlink() and _git(part.parent, "rev-parse", "--show-toplevel"
                                      ).returncode == 0:
            raise RuntimeError(f"{path} goes through {part}, a symlink in a git working tree")
    top = _top_level(path.parent)
    for folder in path.parents:
        if folder.resolve() == top:
            break
    else:
        raise RuntimeError(f"{path} does not reach {top}")
    name = path.relative_to(folder).as_posix()
    if _git(top, "ls-files", "--error-unmatch", "--", name).returncode != 0:
        raise RuntimeError(f"{path} is not tracked by git")
    if _git(top, "diff", "--quiet", "HEAD", "--", name).returncode != 0:
        raise RuntimeError(f"{path} differs from the last commit")
    # `diff` trusts the index, which can be told to skip a file. Compare the bytes too.
    committed = _git(top, "rev-parse", "--verify", "--quiet", f"HEAD:{name}")
    current = _git(top, "hash-object", "--no-filters", "--", name)
    if (committed.returncode != 0 or current.returncode != 0
            or committed.stdout.strip() != current.stdout.strip()):
        raise RuntimeError(f"{path} differs from the last commit")


def code_identity(repo: Path) -> dict:
    """`{"commit": HEAD's sha, "dirty": bool}`. Dirty means tracked files under
    `crowding/` or `configs/crowding.yaml` differ from HEAD, or an untracked `.py` file
    is under `crowding/` (R57: Python can import it, but the commit doesn't record it)."""
    commit, tracked, untracked = _code_state(repo)
    return {"commit": commit, "dirty": tracked or untracked}


def _code_state(repo: Path) -> tuple[str, bool, bool]:
    """HEAD's sha, whether tracked code differs from HEAD, and `untracked_code`."""
    top = _top_level(Path(repo))
    head = _git(top, "rev-parse", "--verify", "HEAD")
    if head.returncode != 0:
        raise RuntimeError(f"{top} has no commit: {head.stderr.strip()}")
    diff = _git(top, "diff", "--quiet", "HEAD", "--", *_CODE)
    if diff.returncode not in (0, 1):
        raise RuntimeError(f"git diff failed in {top}: {diff.stderr.strip()}")
    tracked = diff.returncode == 1 or _hidden_changes(top)
    return head.stdout.strip(), tracked, untracked_code(top)


def _hidden_changes(top: Path) -> bool:
    """Whether any file HEAD has under _CODE is missing or has other bytes on disk.

    `diff` trusts the index, which --skip-worktree or --assume-unchanged can tell to
    ignore a file, so this reads the files themselves.
    """
    listed = _git(top, "ls-tree", "-r", "-z", "HEAD", "--", *_CODE)
    if listed.returncode != 0:
        raise RuntimeError(f"git ls-tree failed in {top}: {listed.stderr.strip()}")
    committed = {}
    for entry in filter(None, listed.stdout.split("\0")):
        info, name = entry.split("\t", 1)
        committed[name] = info.split()[2]
    if not committed:
        return False
    if not all((top / name).is_file() for name in committed):
        return True
    current = _git(top, "hash-object", "--no-filters", "--", *committed)
    if current.returncode != 0:
        raise RuntimeError(f"git hash-object failed in {top}: {current.stderr.strip()}")
    return current.stdout.split() != list(committed.values())


# --- Periods and days ----------------------------------------------------------


def stage_months(stage: str, cfg: dict) -> list[str]:
    """The target months of a stage, from `periods`. The gap month is never scored.

    Each month M is forecast with data up to `cutoff_for(M)`.
    """
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}, got {stage!r}")
    first, last = cfg["periods"][stage]
    return [str(month) for month in pd.period_range(first, last, freq="M")]


def scored_days(month: str, actual_history: History) -> list[date]:
    """Every day of `month` up to `actual_history.last_full_day`.

    Only ACTUALS_CUTOFF, the still-open last day of the test period, may be left out.
    Any other missing day raises ValueError.
    """
    return _days_through(month, actual_history, ACTUALS_CUTOFF)


def _replay_days(target: str, actuals: History) -> list[date]:
    """The days of `target` that a replay scores: up to `actuals.last_full_day`. Only the
    target's own last day, still open in calendar-dated data, may be left out."""
    return _days_through(target, actuals, month_days(target)[-1])


def _days_through(month: str, history: History, open_day: date) -> list[date]:
    """Every day of `month` up to `history.last_full_day`. Only `open_day` may be missing."""
    days = month_days(month)
    if days[0] < history.first_day:
        raise ValueError(f"{month} starts before the first stored day, {history.first_day}")
    scored = [day for day in days if day <= history.last_full_day]
    missing = days[len(scored):]
    if missing and missing != [open_day]:
        raise ValueError(f"{month} is missing {len(missing)} days from {missing[0]}; "
                         f"only {open_day} may be left out")
    return scored


# --- Run identity and inputs ---------------------------------------------------

DEFAULT_CONFIG = Path("configs/crowding.yaml")
DEFAULT_METHOD = Path("configs/crowding_method.json")
REPORT_KIND = "evaluation"
REPLAY_KIND = "backtest"
WAITING = "waiting for data"

log = logging.getLogger(__name__)

# The crowding package. Its repository is the default for a run's code identity.
_PACKAGE = Path(__file__).resolve().parent
# The reports each stage needs, committed, before it runs.
_EARLIER = {"selection": (), "comparison": ("selection",), "test": ("selection", "comparison")}
# The month files that `History.until` reads.
_MONTH_FILES = "[0-9][0-9][0-9][0-9]-[0-9][0-9].parquet"
_SETTINGS = ("station_spec", "share_weeks", "share_alpha", "baseline_days")


def untracked_code(repo: Path) -> bool:
    """Whether any untracked `.py` file is under `crowding/`, ignored ones included.

    Python can import such a file, but the commit doesn't record it.
    """
    top = _top_level(Path(repo))
    listed = _git(top, "ls-files", "--others", "-z", "--", "crowding")
    if listed.returncode != 0:
        raise RuntimeError(f"git ls-files failed in {top}: {listed.stderr.strip()}")
    return any(name.endswith(".py") for name in listed.stdout.split("\0"))


def run_identity(repo: Path) -> dict:
    """The code a run used. `dirty` is `code_identity`'s: True if tracked crowding code
    differs from HEAD (`tracked_changes`) or `untracked_code` is True."""
    commit, tracked, untracked = _code_state(repo)
    return {"code_commit": commit, "dirty": tracked or untracked,
            "tracked_changes": tracked, "untracked_code": untracked}


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_config(cfg: Path | str | None) -> tuple[dict, str]:
    """The config and the sha256 of its file, from one read of the bytes."""
    if isinstance(cfg, dict):
        raise TypeError("cfg is the config file's path, so that its sha256 can be recorded")
    content = Path(DEFAULT_CONFIG if cfg is None else cfg).read_bytes()
    return yaml.safe_load(content), hashlib.sha256(content).hexdigest()


def _data_files(data: Path, last_month: str) -> dict[str, str]:
    """sha256 of meta.json and of each stored month up to `last_month`: the files that
    `History.until` reads for a cutoff in that month. Names are relative to `data`."""
    months = sorted(p.name for p in (data / "trips").glob(_MONTH_FILES)
                    if p.stem <= last_month)
    return {name: _file_sha256(data / name)
            for name in ["meta.json", *(f"trips/{m}" for m in months)]}


def _check_start(history: History, cfg: dict) -> None:
    start = date.fromisoformat(str(cfg["history_start"]))
    if history.first_day < start:
        raise ValueError(f"the data starts on {history.first_day}, before history_start, "
                         f"{start}")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Scores for reports ------------------------------------------------------


def _on_days(frame: pd.DataFrame, days: list[date]) -> pd.DataFrame:
    """Only the rows on `days`. Nothing outside the scored days is ever scored."""
    keep = pd.DatetimeIndex(frame["service_date"]).isin(pd.DatetimeIndex(days).as_unit("us"))
    return frame[keep].reset_index(drop=True)


def _totals(frame: pd.DataFrame) -> dict:
    return {"abs_err": _sum(frame["abs_err"]), "actual": _sum(frame["actual"]),
            "forecast": _sum(frame["forecast"])}


def _pool(found: list[dict]) -> dict:
    return {key: math.fsum(t[key] for t in found) for key in ("abs_err", "actual", "forecast")}


def _rates(totals: dict) -> dict:
    """The totals with WAPE and bias in percent, or None if there are no actual riders."""
    actual = totals["actual"]
    return {**totals,
            "wape": 100.0 * totals["abs_err"] / actual if actual else None,
            "bias": 100.0 * (totals["forecast"] - actual) / actual if actual else None}


def _by_month(found: dict[str, dict]) -> dict:
    """Pooled rates, then rates by month, from each month's totals."""
    months = sorted(found)
    return {**_rates(_pool([found[m] for m in months])),
            "by_month": [{"month": m, **_rates(found[m])} for m in months]}


def _outside(frame: pd.DataFrame, network: Network, cfg: dict) -> dict:
    riders = _sum(frame["riders"])
    share = outside_share(frame, network, cfg) if riders > 0 else 0.0
    return {"outside": share * riders, "riders": riders}


def _outside_block(found: dict[str, dict]) -> dict:
    def share(t: dict) -> float | None:
        return t["outside"] / t["riders"] if t["riders"] else None

    months = sorted(found)
    pooled = {key: math.fsum(found[m][key] for m in months) for key in ("outside", "riders")}
    return {"share": share(pooled),
            "by_month": [{"month": m, "share": share(found[m])} for m in months]}


def _section_month(forecast: pd.DataFrame, actual: pd.DataFrame, network: Network,
                   cfg: dict, cuts: dict) -> dict:
    """One month's section totals, by day type and holiday, the forecast's riders
    outside operating cells, and how many scored cells' labels match (`cuts` are the
    thresholds from the month's cutoff)."""
    errors = section_errors(forecast, actual, network, cfg)
    return {"total": _totals(errors),
            "day_type": {str(k): _totals(g) for k, g in errors.groupby("day_type", sort=True)},
            "holiday": {bool(k): _totals(g) for k, g in errors.groupby("holiday", sort=True)},
            "outside": _outside(forecast, network, cfg),
            "labels": label_counts(errors, cuts)}


def _section_block(found: dict[str, dict]) -> dict:
    kinds, holidays = {}, {}
    for month in sorted(found):
        for kind, totals in found[month]["day_type"].items():
            kinds.setdefault(kind, []).append(totals)
        for holiday, totals in found[month]["holiday"].items():
            holidays.setdefault(holiday, []).append(totals)
    return {**_by_month({m: s["total"] for m, s in found.items()}),
            "by_day_type": [{"day_type": k, **_rates(_pool(kinds[k]))} for k in sorted(kinds)],
            "by_holiday": [{"holiday": k, **_rates(_pool(holidays[k]))}
                           for k in sorted(holidays)]}


def _label_rate(counts: dict) -> dict:
    cells = counts["cells"]
    return {**counts, "share": counts["matched"] / cells if cells else None}


def _label_block(found: dict[str, dict]) -> dict:
    """Pooled label matches, then by month, from each month's `_section_month`."""
    months = sorted(found)
    pooled = {key: sum(found[m]["labels"][key] for m in months) for key in ("matched", "cells")}
    return {**_label_rate(pooled),
            "by_month": [{"month": m, **_label_rate(found[m]["labels"])} for m in months]}


def _od_rows(frame: pd.DataFrame) -> list[dict]:
    return [{"month": str(r.month), "day_type": str(r.day_type), "abs_err": float(r.abs_err),
             "actual": float(r.actual), "wape": float(r.wape)} for r in frame.itertuples()]


def _past_peaks(history: History) -> pd.Series:
    """Each station's largest station-day riders in the history."""
    return history.station_days().groupby("station")["riders"].max()


def _spec_dict(spec: StationSpec) -> dict:
    return {"kind": spec.kind, "params": spec.params}


def _spec_label(spec: StationSpec) -> str:
    return f"{spec.kind} {json.dumps(spec.params, sort_keys=True)}"


@dataclass(eq=False)
class _Candidate:
    """What one candidate scored, month by month. Only small totals are kept."""
    label: str
    station_days: dict = field(default_factory=dict)   # month -> totals
    sections: dict = field(default_factory=dict)       # month -> _section_month
    od: list = field(default_factory=list)             # _od_rows of each month
    largest: dict | None = None
    warnings: Counter = field(default_factory=Counter)
    removed: str | None = None

    def station_wape(self) -> float | None:
        return _rates(_pool(list(self.station_days.values())))["wape"]

    def section_wape(self) -> float | None:
        return _rates(_pool([s["total"] for s in self.sections.values()]))["wape"]

    def add_largest(self, rows: pd.DataFrame, peaks: pd.Series) -> None:
        """Keep the station-day forecast that is largest against its station's past peak."""
        peak = rows["station"].map(peaks).to_numpy(dtype="float64", na_value=0.0)
        riders = rows["riders"].to_numpy(dtype="float64")
        known = peak > 0
        for station in sorted(set(rows["station"][~known & (riders > 0)])):
            self.warnings[f"{station}: a forecast above 0 with no past riders"] += 1
        if not known.any():
            return
        ratio = np.full(len(rows), -np.inf)
        ratio[known] = riders[known] / peak[known]
        i = int(np.argmax(ratio))    # the first of equals: rows are by date, then station
        if self.largest is None or ratio[i] > self.largest["ratio"]:
            self.largest = {
                "station": str(rows["station"].iloc[i]),
                "service_date": pd.Timestamp(rows["service_date"].iloc[i]).date().isoformat(),
                "ratio": float(ratio[i]), "forecast": float(riders[i]),
                "past_max": float(peak[i])}


def _best(found: list[_Candidate], score: str, what: str) -> int:
    """The kept candidate with the lowest score. Ties go to the earlier one."""
    kept = [i for i, c in enumerate(found) if c.removed is None]
    if not kept:
        raise RuntimeError(f"no {what} candidate is left: every one failed")
    values = {i: getattr(found[i], score)() for i in kept}
    if any(v is None for v in values.values()):
        raise RuntimeError(f"no actual riders to score the {what} candidates with")
    return min(kept, key=values.__getitem__)


def _warnings(found: list[_Candidate]) -> list[dict]:
    out = []
    for candidate in found:
        if candidate.removed:
            out.append({"candidate": candidate.label, "count": 1,
                        "warning": f"removed: {candidate.removed}"})
        out += [{"candidate": candidate.label, "count": count, "warning": text}
                for text, count in sorted(candidate.warnings.items())]
    return out


def _largest_list(found: list[_Candidate]) -> list[dict]:
    return [{"candidate": c.label, **c.largest} for c in found
            if c.removed is None and c.largest is not None]


# --- Stages ----------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class _Actual:
    """One month's reconstructed actuals, on its scored days only."""
    days: list[date]
    stations: pd.DataFrame
    trips: pd.DataFrame | None = None
    sections: pd.DataFrame | None = None


@dataclass(frozen=True, eq=False)
class _Stage:
    data: Path
    network: Network
    cfg: dict
    workers: int
    actuals: History              # the only actuals: up to ACTUALS_CUTOFF
    actual_days: pd.DataFrame     # its station-days

    def actual(self, month: str, sections: bool) -> _Actual:
        days = scored_days(month, self.actuals)
        stations = _on_days(self.actual_days, days)
        if not sections:
            return _Actual(days, stations)
        trips = _on_days(self.actuals.trips(days[0], days[-1]), days)
        found = section_methods.reconstruct(trips, self.network, self.cfg).sections
        return _Actual(days, stations, trips, _on_days(found, days))

    def history(self, month: str) -> History:
        """The forecast history for `month`. Release it before asking for another."""
        return History.until(self.data, cutoff_for(month))

    def forecast(self, candidate: _Candidate, history: History, month: str,
                 spec: StationSpec, actual: _Actual, peaks: pd.Series) -> pd.DataFrame:
        """Station forecasts on the scored days, scored. Raises FitFailed."""
        found = station_methods.forecast_stations(history, month_days(month), spec, self.cfg,
                                                  self.workers)
        rows = _on_days(found.rows, actual.days)
        candidate.station_days[month] = _totals(station_errors(rows, actual.stations))
        for station, notes in found.warnings.items():
            for note in notes:
                candidate.warnings[f"{station}: {note}"] += 1
        candidate.add_largest(rows, peaks)
        return rows

    def split(self, history: History, rows: pd.DataFrame, weeks: int,
              alpha: float) -> pd.DataFrame:
        """The station method's trips. Raises NoShares."""
        table = section_methods.shares(history, weeks, alpha, self.cfg)
        return section_methods.split(rows, table, self.cfg)

    def thresholds(self, history: History) -> dict:
        """Label thresholds from the month's own forecast History, at its cutoff."""
        return crowding_table.thresholds(history, self.network, self.cfg)

    def score_trips(self, candidate: _Candidate, month: str, trips: pd.DataFrame,
                    actual: _Actual, cuts: dict) -> None:
        trips = _on_days(trips, actual.days)
        found = section_methods.reconstruct(trips, self.network, self.cfg).sections
        candidate.sections[month] = _section_month(_on_days(found, actual.days),
                                                   actual.sections, self.network, self.cfg,
                                                   cuts)
        candidate.od += _od_rows(od_errors(trips, actual.trips, self.cfg))

    def baseline(self, candidate: _Candidate, history: History, month: str, n: int,
                 actual: _Actual, peaks: pd.Series, cuts: dict) -> None:
        days = month_days(month)
        rows = _on_days(station_methods.baseline_stations(history, days, n, self.cfg),
                        actual.days)
        candidate.station_days[month] = _totals(station_errors(rows, actual.stations))
        candidate.add_largest(rows, peaks)
        found = section_methods.baseline_sections(history, days, n, self.network, self.cfg)
        candidate.sections[month] = _section_month(_on_days(found, actual.days),
                                                   actual.sections, self.network, self.cfg,
                                                   cuts)


def _method_scores(model: _Candidate, base: _Candidate) -> dict:
    return {"stations": {"station_day": _by_month(model.station_days),
                         "section": _section_block(model.sections), "od_hour": model.od},
            "baseline": {"station_day": _by_month(base.station_days),
                         "section": _section_block(base.sections)}}


def _label_match(model: _Candidate, base: _Candidate) -> dict:
    return {"stations": _label_block(model.sections), "baseline": _label_block(base.sections)}


def _outside_shares(model: _Candidate, base: _Candidate, actual: dict) -> dict:
    return {"stations": _outside_block({m: s["outside"] for m, s in model.sections.items()}),
            "baseline": _outside_block({m: s["outside"] for m, s in base.sections.items()}),
            "actual": _outside_block(actual)}


def _selection(stage: _Stage, months: list[str]) -> dict:
    """D7: choose the station model, then the shares, then the baseline's n."""
    cfg = stage.cfg
    specs = station_methods.candidates(cfg)
    models = [_Candidate(_spec_label(spec)) for spec in specs]
    rows: list[dict] = [{} for _ in specs]

    # Pass A: every station model, scored by pooled station-day WAPE.
    for month in months:
        log.info("selection, station models: %s", month)
        actual = stage.actual(month, sections=False)
        history = stage.history(month)
        peaks = _past_peaks(history)
        for i, spec in enumerate(specs):
            if models[i].removed is None:
                try:
                    rows[i][month] = stage.forecast(models[i], history, month, spec, actual,
                                                    peaks)
                except FitFailed as e:      # only this removes a station model
                    models[i].removed, rows[i] = str(e), {}
        del history, actual, peaks
    best = _best(models, "station_wape", "station")
    chosen_rows = rows[best]
    del rows

    # Pass B: shares for the chosen model, and the baseline's n, by pooled section WAPE.
    settings = [(w, a) for w in cfg["candidates"]["share_weeks"]
                for a in cfg["candidates"]["share_alpha"]]
    splits = [_Candidate(f"share_weeks={w} share_alpha={a}") for w, a in settings]
    ns = list(cfg["candidates"]["baseline_days"])
    bases = [_Candidate(f"baseline_days={n}") for n in ns]
    actual_outside = {}
    for month in months:
        log.info("selection, shares and baselines: %s", month)
        actual = stage.actual(month, sections=True)
        actual_outside[month] = _outside(actual.sections, stage.network, cfg)
        history = stage.history(month)
        peaks = _past_peaks(history)
        cuts = stage.thresholds(history)
        for j, (weeks, alpha) in enumerate(settings):
            if splits[j].removed is None:
                try:
                    trips = stage.split(history, chosen_rows[month], weeks, alpha)
                except NoShares as e:       # only this removes a share candidate
                    splits[j].removed = str(e)
                    continue
                stage.score_trips(splits[j], month, trips, actual, cuts)
                del trips
        for k, n in enumerate(ns):
            stage.baseline(bases[k], history, month, n, actual, peaks, cuts)
        # The month's actual trips and sections go with its History, before the next.
        del history, actual, peaks, cuts
    share = _best(splits, "section_wape", "share")
    if not bases:
        raise RuntimeError("no baseline candidate is left: baseline_days is empty")
    base = _best(bases, "section_wape", "baseline")

    model = models[best]
    # The chosen station method: pass A's station-day scores, pass B's section scores.
    joined = replace(splits[share], station_days=model.station_days, largest=model.largest)
    weeks, alpha = settings[share]
    return {
        "candidates": {
            "stations": [{"spec": _spec_dict(spec), "removed": c.removed,
                          "station_day_wape": None if c.removed else c.station_wape()}
                         for spec, c in zip(specs, models)],
            "shares": [{"share_weeks": w, "share_alpha": a, "removed": c.removed,
                        "section_wape": None if c.removed else c.section_wape()}
                       for (w, a), c in zip(settings, splits)],
            "baseline_days": [{"baseline_days": n, "section_wape": c.section_wape(),
                               "station_day_wape": c.station_wape()}
                              for n, c in zip(ns, bases)]},
        "chosen": {"station_spec": _spec_dict(specs[best]), "share_weeks": weeks,
                   "share_alpha": alpha, "baseline_days": ns[base]},
        "scores": _method_scores(joined, bases[base]),
        "label_match": _label_match(joined, bases[base]),
        "outside_share": _outside_shares(joined, bases[base], actual_outside),
        "largest_forecast": _largest_list([*models, *bases]),
        "warnings": _warnings([*models, *splits, *bases]),
    }


def _fixed(stage: _Stage, months: list[str], chosen: dict
           ) -> tuple[_Candidate, _Candidate, dict]:
    """D8: the selected settings on each month, with no search."""
    spec = StationSpec(chosen["station_spec"]["kind"], chosen["station_spec"]["params"])
    weeks, alpha, n = chosen["share_weeks"], chosen["share_alpha"], chosen["baseline_days"]
    model = _Candidate(f"{_spec_label(spec)} share_weeks={weeks} share_alpha={alpha}")
    base = _Candidate(f"baseline_days={n}")
    actual_outside = {}
    for month in months:
        log.info("%s", month)
        actual = stage.actual(month, sections=True)
        actual_outside[month] = _outside(actual.sections, stage.network, stage.cfg)
        history = stage.history(month)
        peaks = _past_peaks(history)
        cuts = stage.thresholds(history)
        try:
            rows = stage.forecast(model, history, month, spec, actual, peaks)
            trips = stage.split(history, rows, weeks, alpha)
        except (FitFailed, NoShares) as e:
            raise RuntimeError(f"the selected settings failed for {month}, so no candidate "
                               f"is left: {e}") from e
        stage.score_trips(model, month, trips, actual, cuts)
        del trips
        stage.baseline(base, history, month, n, actual, peaks, cuts)
        del history, actual, peaks, rows, cuts
    return model, base, actual_outside


def _monthly(model: _Candidate, base: _Candidate) -> pd.DataFrame:
    def totals(c: _Candidate) -> pd.DataFrame:
        return pd.DataFrame([(m, s["total"]["abs_err"], s["total"]["actual"])
                             for m, s in sorted(c.sections.items())],
                            columns=["month", "abs_err", "actual"])
    return paired_months(totals(model), totals(base))


def _records(frame: pd.DataFrame) -> list[dict]:
    return [{"month": str(r.month), "abs_err_model": float(r.abs_err_model),
             "abs_err_baseline": float(r.abs_err_baseline), "actual": float(r.actual)}
            for r in frame.itertuples()]


def _earlier_reports(out: Path, stage: str, config_sha: str) -> dict[str, tuple[dict, str]]:
    """The earlier reports and their sha256, each read once, right after the check that
    it is committed. Checks that each is the right report, made with this config file
    (R60: any byte change is refused), and that comparison.json used this selection.json.
    """
    found = {}
    for name in _EARLIER[stage]:
        path = out / f"{name}.json"
        require_committed(path)
        content = path.read_bytes()
        report = json.loads(content)
        if report.get("stage") != name or report.get("kind") != REPORT_KIND:
            raise ValueError(f"{path} is not a {name} report")
        if report["inputs"]["config_sha256"] != config_sha:
            raise ValueError(f"{name}.json used a different config file; no setting may "
                             "change between stages")
        found[name] = (report, hashlib.sha256(content).hexdigest())
    if "comparison" in found and (found["comparison"][0]["earlier_reports"].get("selection")
                                  != found["selection"][1]):
        raise ValueError("comparison.json was made from a different selection.json")
    return found


def _same_inputs(earlier: dict[str, tuple[dict, str]], key: str, value, what: str) -> None:
    """Every earlier report's `inputs[key]` must equal this run's."""
    for name, (report, _) in earlier.items():
        if report["inputs"][key] != value:
            raise ValueError(f"{name}.json used {what} other than this run's; every "
                             "stage must use the same")


def _month_entry(month: str, actuals: History) -> dict:
    days = scored_days(month, actuals)
    scored = set(days)
    return {"month": month, "cutoff": cutoff_for(month).isoformat(),
            "scored_days": len(days), "first_scored": days[0].isoformat(),
            "last_scored": days[-1].isoformat(),
            "left_out": [d.isoformat() for d in month_days(month) if d not in scored]}


def run_stage(stage: str, *, data: Path, network: Path, out: Path, workers: int,
              cfg: Path | str | None = None, repo: Path | None = None,
              allow_dirty: bool = False, method_out: Path = DEFAULT_METHOD) -> dict:
    """Run one evaluation stage and write `<out>/<stage>.json`. Returns the report.

    `cfg` is the config file's path (default configs/crowding.yaml), and `repo` is the
    repository whose crowding code is recorded (default: this package's). Checks, in
    this order: the source is confirmed; the earlier reports are committed, and were made
    with this config file (and, for `test`, comparison.json from this selection.json);
    the report (and for `test`, `method_out`) doesn't exist yet; the earlier reports used
    this network and these data files; the data doesn't start before `history_start`;
    the code isn't dirty and the config file is committed, unless `allow_dirty` (tests
    only). Only the `history_start` check needs the actuals loaded, so every refusal
    before it is cheap.

    Only `FitFailed` and `NoShares` remove a selection candidate. Any other error stops
    the run, and nothing is written. The `test` stage also writes `method_out`.
    """
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}, got {stage!r}")
    if workers < 1:
        raise ValueError(f"workers must be at least 1, got {workers}")
    config, config_sha = _read_config(cfg)
    config_path = Path(DEFAULT_CONFIG if cfg is None else cfg)
    require_confirmed(config)
    data, out, method_out = Path(data), Path(out), Path(method_out)
    earlier = _earlier_reports(out, stage, config_sha)
    report_path = out / f"{stage}.json"
    for path in [report_path, *([method_out] if stage == "test" else [])]:
        if os.path.lexists(path):
            raise FileExistsError(f"{path} already exists, and a stage never overwrites it")
    if stage == "test" and not method_out.parent.is_dir():
        raise FileNotFoundError(f"{method_out.parent} is not a folder")

    net = load_network(network)
    _same_inputs(earlier, "network_sha256", net.sha256, "a network")
    last_month = f"{ACTUALS_CUTOFF:%Y-%m}"
    files = _data_files(data, last_month)
    _same_inputs(earlier, "data_files", files, "data files")
    actuals = History.until(data, ACTUALS_CUTOFF)
    _check_start(actuals, config)
    identity = run_identity(_PACKAGE if repo is None else Path(repo))
    if not allow_dirty:
        if identity["dirty"]:
            raise RuntimeError("the crowding code is dirty: commit it, and remove untracked "
                               ".py files under crowding/, so the report can say which "
                               "code ran")
        try:
            require_committed(config_path)
        except RuntimeError as e:
            raise RuntimeError(f"the config file must be committed, so the report can say "
                               f"which settings ran: {e}") from e

    months = stage_months(stage, config)
    context = _Stage(data, net, config, workers, actuals, actuals.station_days())
    if stage == "selection":
        part = _selection(context, months)
    else:
        chosen = {key: earlier["selection"][0]["chosen"][key] for key in _SETTINGS}
        model, base, actual_outside = _fixed(context, months, chosen)
        monthly = _monthly(model, base)
        rule = config["ship_rule"]
        part = {"settings": chosen, "monthly": _records(monthly),
                "scores": _method_scores(model, base),
                "label_match": _label_match(model, base),
                "outside_share": _outside_shares(model, base, actual_outside),
                "largest_forecast": _largest_list([model, base]),
                "warnings": _warnings([model, base])}
        if stage == "comparison":
            _check_months(monthly, rule["comparison_months"], "comparison")
            part.update(_comparison_rules(monthly, rule))
        else:
            comparison = pd.DataFrame(earlier["comparison"][0]["monthly"])[_MONTH_COLUMNS]
            decision = ship_decision(comparison, monthly, rule)
            part["decision"] = {"method": decision.method, "rules": dict(decision.rules),
                                **{k: getattr(decision, k) for k in (
                                    "comparison_wape_model", "comparison_wape_baseline",
                                    "wins", "test_wape_model", "test_wape_baseline")}}
    if _data_files(data, last_month) != files:
        raise RuntimeError("the data files changed during the run, so nothing was written")

    payload = {
        "stage": stage, "kind": REPORT_KIND, "generated_at": _now(),
        "months": [_month_entry(m, actuals) for m in months],
        "actuals_cutoff": ACTUALS_CUTOFF.isoformat(),
        "inputs": {"data_files": files, "network_sha256": net.sha256,
                   "config_sha256": config_sha, **identity},
        "earlier_reports": {name: sha for name, (_, sha) in earlier.items()},
        **part}
    out.mkdir(parents=True, exist_ok=True)
    report_sha = write_report(report_path, payload)
    if stage == "test":
        write_report(method_out, {
            "method": payload["decision"]["method"], **chosen,
            "network_sha256": net.sha256, "code_commit": identity["code_commit"],
            "reports_sha256": {**payload["earlier_reports"], "test": report_sha}})
    return payload


# --- Replay ----------------------------------------------------------------------


def _replay_scores(data: Path, target: str, ready: bool, rows: pd.DataFrame,
                   sections: pd.DataFrame, trips: pd.DataFrame | None, network: Network,
                   cfg: dict, cuts: dict | None) -> tuple[dict | None, dict | None, dict]:
    """Scores and label matches against the reconstructed actuals, and the data files
    read for them. `cuts` are the label thresholds from the replay's cutoff.

    R59: the target is scored from its own file, read through its last day, and never
    from a later month's. With calendar dates that day stays open, so it is left out
    and the scores cover the days before it. The later full-month score is Task 8's,
    never a new replay. `ready` is the replay's one check that the target's file
    exists (M1); only without it is the result `(None, None, {})`.
    """
    if not ready:
        return None, None, {}
    files = _data_files(data, target)
    actuals = History.until(data, month_days(target)[-1])
    days = _replay_days(target, actuals)
    actual = _Actual(days, _on_days(actuals.station_days(), days),
                     _on_days(actuals.trips(days[0], days[-1]), days))
    del actuals
    found = section_methods.reconstruct(actual.trips, network, cfg).sections
    actual_sections = _on_days(found, days)
    station = _totals(station_errors(_on_days(rows, days), actual.stations))
    month = _section_month(_on_days(sections, days), actual_sections, network, cfg, cuts)
    block = _section_block({target: month})
    scored = set(days)
    scores = {"days_covered": len(days), "first_day": days[0].isoformat(),
              "last_day": days[-1].isoformat(),
              "left_out": [d.isoformat() for d in month_days(target) if d not in scored],
              "station_day": _rates(station),
              "section": {**_rates(month["total"]), "by_day_type": block["by_day_type"],
                          "by_holiday": block["by_holiday"]},
              "outside_share": {
                  "forecast": _outside_block({target: month["outside"]}),
                  "actual": _outside_block({target: _outside(actual_sections, network,
                                                             cfg)})}}
    if trips is not None:
        scores["od_hour"] = _od_rows(od_errors(_on_days(trips, days), actual.trips, cfg))
    return scores, _label_block({target: month}), files


def replay(target: str, cutoff: date, *, data: Path, network: Path, method: Path | dict,
           out: Path, cfg: Path | str | None = None, repo: Path | None = None) -> dict:
    """Forecast `target` from data up to `cutoff` with the shipped method's settings.

    Never searches. Writes `<out>/replay-<target>.json` ("kind": "backtest") and the
    station and section forecasts as `-stations.parquet` and `-sections.parquet`, all new
    files. Scores them against the target's own file (R59): with calendar dates its
    last day is still open, so it is left out and listed in `scores.left_out`. Only if
    the target's file is missing are the scores null and the status "waiting for data".
    Every file's bytes are made before the first file is created, so a failure leaves
    nothing behind to block a rerun.
    """
    config, config_sha = _read_config(cfg)
    require_confirmed(config)
    if cutoff != cutoff_for(target):
        raise ValueError(f"the cutoff for {target} must be {cutoff_for(target)}, got {cutoff}")
    if isinstance(method, dict):
        chosen, method_sha = method, None
    else:
        content = Path(method).read_bytes()
        chosen, method_sha = json.loads(content), hashlib.sha256(content).hexdigest()
    net = load_network(network)
    if net.sha256 != chosen["network_sha256"]:
        raise ValueError("the network differs from the one the method was chosen with")
    if chosen["method"] not in ("stations", "baseline"):
        raise ValueError(f"unknown method: {chosen['method']!r}")
    out, data = Path(out), Path(data)
    paths = {name: out / f"replay-{target}{suffix}" for name, suffix in (
        ("report", ".json"), ("stations", "-stations.parquet"),
        ("sections", "-sections.parquet"))}
    for path in paths.values():
        if os.path.lexists(path):
            raise FileExistsError(f"{path} already exists, and a replay never overwrites it")

    # M1: decided once. A replay waiting for data computes no thresholds, so they can't
    # stop it; a target file that arrives later in the run changes nothing.
    ready = (data / "trips" / f"{target}.parquet").exists()
    files = _data_files(data, f"{cutoff:%Y-%m}")
    history = History.until(data, cutoff)
    _check_start(history, config)
    identity = run_identity(_PACKAGE if repo is None else Path(repo))
    # Before the forecast, as in the stages, so a failure here costs no fitting.
    cuts = crowding_table.thresholds(history, net, config) if ready else None
    days = month_days(target)
    settings = {key: chosen[key] for key in _SETTINGS}
    found = _Candidate(chosen["method"])
    trips = None
    if chosen["method"] == "stations":
        spec = StationSpec(settings["station_spec"]["kind"], settings["station_spec"]["params"])
        forecast = station_methods.forecast_stations(history, days, spec, config)
        rows = forecast.rows
        for station, notes in forecast.warnings.items():
            for note in notes:
                found.warnings[f"{station}: {note}"] += 1
        trips = section_methods.split(rows, section_methods.shares(
            history, settings["share_weeks"], settings["share_alpha"], config), config)
        sections = section_methods.reconstruct(trips, net, config).sections
    else:
        n = settings["baseline_days"]
        rows = station_methods.baseline_stations(history, days, n, config)
        sections = section_methods.baseline_sections(history, days, n, net, config)
    found.add_largest(rows, _past_peaks(history))
    del history
    scores, labels, scored_files = _replay_scores(data, target, ready, rows, sections, trips,
                                                  net, config, cuts)
    if (_data_files(data, f"{cutoff:%Y-%m}") != files
            or (scored_files and _data_files(data, target) != scored_files)):
        raise RuntimeError("the data files changed during the replay, so nothing was written")

    payload = {
        "kind": REPLAY_KIND, "target": target, "cutoff": cutoff.isoformat(),
        "generated_at": _now(), "method": chosen["method"], "settings": settings,
        "inputs": {"data_files": {**files, **scored_files}, "network_sha256": net.sha256,
                   "config_sha256": config_sha, "method_sha256": method_sha, **identity},
        "forecast": {"first_day": days[0].isoformat(), "last_day": days[-1].isoformat(),
                     "station_riders": _sum(rows["riders"]),
                     "section_riders": _sum(sections["riders"]),
                     "largest_forecast": found.largest, "warnings": _warnings([found])},
        "status": "scored" if scores is not None else WAITING, "scores": scores,
        "label_match": labels}
    # M8: every file's bytes first, so a payload that isn't JSON leaves no file.
    contents = {"report": _report_bytes(payload)}
    for name, frame in (("stations", rows), ("sections", sections)):
        buffer = io.BytesIO()
        frame.to_parquet(buffer, index=False)
        contents[name] = buffer.getvalue()
    out.mkdir(parents=True, exist_ok=True)
    for name in ("stations", "sections", "report"):
        _write_new(paths[name], contents[name])
    return payload


# --- Command line ------------------------------------------------------------------


def _safe_message(error: BaseException) -> str:
    """The error's type, and its message only if crowding's own code raised it. A
    library's message can quote raw rows or paths."""
    frames = traceback.extract_tb(error.__traceback__)
    inside = bool(frames) and Path(frames[-1].filename).resolve().is_relative_to(_PACKAGE)
    name = type(error).__name__
    return f"{name}: {error}" if inside else f"{name} (raised by a library; message not shown)"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m crowding.evaluate",
        description="Run one fixed evaluation stage, in order, or replay the shipped method.")
    commands = parser.add_subparsers(dest="command", required=True)
    for stage in STAGES:
        found = commands.add_parser(stage, help=f"run the {stage} stage once")
        found.add_argument("--data", type=Path, required=True, help="stored months (ROOT)")
        found.add_argument("--network", type=Path, required=True)
        found.add_argument("--out", type=Path, required=True,
                           help="the reports folder, e.g. evaluation/outputs/crowding")
        found.add_argument("--workers", type=int, default=4,
                           help="worker processes (default 4: projected, not measured; "
                                "Task 11 measures it)")
        found.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    found = commands.add_parser("replay", help="forecast one month with the shipped method")
    found.add_argument("--target", required=True, help="YYYY-MM")
    found.add_argument("--cutoff", type=date.fromisoformat, required=True, help="YYYY-MM-DD")
    found.add_argument("--data", type=Path, required=True)
    found.add_argument("--network", type=Path, required=True)
    found.add_argument("--method", type=Path, required=True)
    found.add_argument("--out", type=Path, required=True)
    found.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handler, level = logging.StreamHandler(sys.stderr), log.level
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        if args.command == "replay":
            result = replay(args.target, args.cutoff, data=args.data, network=args.network,
                            method=args.method, out=args.out, cfg=args.config)
            print(f"replay {args.target}: {result.get('status')}, written to {args.out}")
        else:
            run_stage(args.command, data=args.data, network=args.network, out=args.out,
                      workers=args.workers, cfg=args.config)
            print(f"wrote {args.out / f'{args.command}.json'}")
    except Exception as e:   # no traceback: it can show library messages
        print(f"crowding.evaluate {args.command} failed: {_safe_message(e)}", file=sys.stderr)
        return 1
    finally:
        log.removeHandler(handler)
        log.setLevel(level)
    return 0


if __name__ == "__main__":
    sys.exit(main())
