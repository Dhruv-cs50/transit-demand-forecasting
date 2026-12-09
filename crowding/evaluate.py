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

This file also has the guards that keep stage reports fixed once written, and the
evaluation periods.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from crowding.contract import (
    day_type,
    is_sunday_service,
    load_config,
    month_days,
    other_holidays,
)
from crowding.network import FIRST_HOUR, LAST_HOUR, Network
from crowding.source import DATE_DTYPE, History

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


def ship_decision(comparison: pd.DataFrame, test: pd.DataFrame,
                  rule: dict | None = None) -> Decision:
    """Apply the fixed ship rule. Each frame has `month, abs_err_model,
    abs_err_baseline, actual` (see `paired_months`). `rule` defaults to the config's."""
    if rule is None:
        rule = load_config()["ship_rule"]
    _check_months(comparison, rule["comparison_months"], "comparison")
    _check_months(test, rule["test_months"], "test")

    model, base = _pooled(comparison, "abs_err_model"), _pooled(comparison, "abs_err_baseline")
    improvement = _at_most(model, (1 - rule["min_improvement"]) * base)
    # A win must beat the baseline by more than rounding, so a tie is never a win.
    wins = sum(
        m < b - ROUNDING * max(1.0, abs(b)) for m, b in zip(
            comparison["abs_err_model"].to_numpy(dtype="float64"),
            comparison["abs_err_baseline"].to_numpy(dtype="float64")))
    test_model, test_base = _pooled(test, "abs_err_model"), _pooled(test, "abs_err_baseline")
    rules = {"improvement": bool(improvement), "wins": bool(wins >= rule["min_wins"]),
             "test": bool(_at_most(test_model, test_base))}
    return Decision("stations" if all(rules.values()) else "baseline", rules,
                    float(model), float(base), int(wins), float(test_model),
                    float(test_base))


# --- Report guards -----------------------------------------------------------


def write_report(path: Path, payload: dict) -> str:
    """Write canonical JSON to a new file and return the sha256 of its bytes.

    Raises FileExistsError, changing nothing, if anything is already at `path`,
    including a symlink. The bytes are made before the file is created, so a payload
    that isn't JSON leaves no file.
    """
    content = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False)
               + "\n").encode("utf-8")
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
    `crowding/` or `configs/crowding.yaml` differ from HEAD. Untracked files don't count."""
    top = _top_level(Path(repo))
    head = _git(top, "rev-parse", "--verify", "HEAD")
    if head.returncode != 0:
        raise RuntimeError(f"{top} has no commit: {head.stderr.strip()}")
    diff = _git(top, "diff", "--quiet", "HEAD", "--", *_CODE)
    if diff.returncode not in (0, 1):
        raise RuntimeError(f"git diff failed in {top}: {diff.stderr.strip()}")
    return {"commit": head.stdout.strip(),
            "dirty": diff.returncode == 1 or _hidden_changes(top)}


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
    days = month_days(month)
    if days[0] < actual_history.first_day:
        raise ValueError(f"{month} starts before the first stored day, "
                         f"{actual_history.first_day}")
    scored = [day for day in days if day <= actual_history.last_full_day]
    missing = days[len(scored):]
    if missing and missing != [ACTUALS_CUTOFF]:
        raise ValueError(f"{month} is missing {len(missing)} days from {missing[0]}; "
                         f"only {ACTUALS_CUTOFF} may be left out")
    return scored
