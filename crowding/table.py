"""Crowding labels and the serving table that the assistant reads.

A label compares one section-hour's estimated riders with the same section and direction
across the hours it operates in a normal week:

- **Thresholds:** the 33rd and 67th percentiles (`numpy.percentile`, linear) of that
  section-direction's reconstructed hourly riders over the `WEEKS` complete Monday-Sunday
  weeks before the cutoff. Every operating hour of those weeks counts, and an hour with no
  riders counts as 0. Days listed in `disruptions` are left out of the thresholds only,
  never out of any score.
- **Level:** `quieter` at or below the 33rd percentile, `busy` above the 67th, otherwise
  `moderate`.

Section riders are estimates from the schedule. Nobody measured them, and they are not
seats or a live count.

The serving table is JSON version 1 (see `build_table`). Its bytes come from
`table_bytes`, so two builds with the same inputs and `created_at` are byte-identical.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime
from typing import Literal

import numpy as np
import pandas as pd

from crowding.contract import day_type
from crowding.network import DAY_TYPES, FIRST_HOUR, LAST_HOUR, Network
from crowding.sections import reconstruct
from crowding.source import DATE_DTYPE, History
from machine_learning_files.bart_stations import CODE_TO_NAME

VERSION = 1
# Complete Monday-Sunday weeks before the cutoff that the thresholds use.
WEEKS = 12
# The most days after `data_through` a table may cover. Equals `stale_days` in
# configs/crowding.yaml (a test checks this).
STALE_DAYS = 62
LEVELS = ("quieter", "moderate", "busy")
FORECAST_TYPES = ("month_ahead", "refreshed")
METHODS = ("stations", "baseline")
# Start minutes are rounded to six decimals, as in the network file. Its times are whole
# or half seconds, so this changes no time by as much as a millisecond.
MINUTE_DECIMALS = 6

_META = ("forecast_type", "method", "data_through", "created_at", "day_types")
_CREATED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CELL = ["service_date", "section", "service_hour"]
_ONE_WEEK = 7


# --- Labels ----------------------------------------------------------------------


def _check_cuts(p33: float, p67: float, name: str = "thresholds") -> None:
    if not (math.isfinite(p33) and math.isfinite(p67) and p33 <= p67):
        raise ValueError(f"{name} must be finite, with the 33rd percentile at or below "
                         "the 67th")


def level(riders: float, p33: float, p67: float) -> Literal["quieter", "moderate", "busy"]:
    """`quieter` at or below `p33`, `moderate` at or below `p67`, otherwise `busy`."""
    _check_cuts(p33, p67)
    if not (math.isfinite(riders) and riders >= 0):
        raise ValueError("riders must be finite and not negative")
    if riders <= p33:
        return "quieter"
    if riders <= p67:
        return "moderate"
    return "busy"


def level_codes(riders: np.ndarray, p33: np.ndarray, p67: np.ndarray) -> np.ndarray:
    """`level` for many values at once, as positions in LEVELS (0, 1 or 2).

    The inputs must already be checked: finite riders that are not negative, and
    `p33 <= p67` in every row.
    """
    riders = np.asarray(riders, dtype="float64")
    return ((riders > p33).astype("int8") + (riders > p67)).astype("int8")


# --- Thresholds ------------------------------------------------------------------


def _disruption_days(cfg: dict) -> set[date]:
    """The dates in `disruptions`. YAML gives a date or, if quoted, its ISO text.

    Each entry is `{date, reason, source}`, with a reason and a source that aren't
    empty: a disruption changes the thresholds and so every label, so it must be
    traceable.
    """
    days = set()
    for entry in cfg.get("disruptions") or []:
        if not isinstance(entry, dict):
            raise ValueError("every disruption must be a date, a reason and a source")
        value = entry.get("date")
        if isinstance(value, date) and not isinstance(value, datetime):
            day = value
        else:
            day = _read_iso_date(value, "every disruption's date")
        for key in ("reason", "source"):
            text = entry.get(key)
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"every disruption needs a {key}, as text")
        days.add(day)
    return days


def _operating_grid(network: Network, kind: str) -> pd.DataFrame:
    cells = sorted(network.operating(kind))
    return pd.DataFrame({"section": pd.Index([c[0] for c in cells], dtype="str"),
                         "service_hour": np.array([c[1] for c in cells], dtype="int64")})


def _week_values(history: History, week: list[date], network: Network, cfg: dict,
                 grids: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """`section, riders` for every operating cell on these days, with no riders as 0."""
    stamps = pd.DatetimeIndex(week).as_unit("us")
    trips = history.trips(week[0], week[-1])
    trips = trips[trips["service_date"].isin(stamps)].reset_index(drop=True)
    found = reconstruct(trips, network, cfg).sections if len(trips) else None
    del trips
    grid = pd.concat([grids[day_type(day, cfg)].assign(service_date=stamp)
                      for day, stamp in zip(week, stamps)], ignore_index=True)
    if found is None or found.empty:
        grid["riders"] = 0.0
    else:
        grid = grid.merge(found.astype({"service_date": DATE_DTYPE}), on=_CELL, how="left")
        grid["riders"] = grid["riders"].fillna(0.0)
    return grid[["section", "riders"]]


def thresholds(history: History, network: Network, cfg: dict) -> dict[str, tuple[float, float]]:
    """The 33rd and 67th percentiles of each section-direction's reconstructed hourly
    riders, over every operating hour of the `WEEKS` complete weeks before the cutoff.

    Keyed by section ("EM>MT"), across all day types. Hours with no riders count as 0.
    Days in `cfg["disruptions"]` are left out. Reads and reconstructs one week at a time,
    so it holds no more than a week of trips. Riders outside operating hours don't count.

    Raises ValueError if the weeks start before `history_start`, if every day is left
    out, or if a section that operates on some day type has no hours left.
    """
    days = history.complete_weeks(WEEKS)
    start = date.fromisoformat(str(cfg["history_start"]))
    if days[0] < start:
        raise ValueError(f"the last {WEEKS} complete weeks start on {days[0]}, before "
                         f"history_start, {start}")
    left_out = _disruption_days(cfg)
    kept = [day for day in days if day not in left_out]
    if not kept:
        raise ValueError(f"every day of the last {WEEKS} complete weeks is left out as a "
                         "disruption")
    grids = {kind: _operating_grid(network, kind) for kind in DAY_TYPES}
    parts = []
    for i in range(0, len(days), _ONE_WEEK):
        week = [day for day in days[i:i + _ONE_WEEK] if day not in left_out]
        if week:
            parts.append(_week_values(history, week, network, cfg, grids))
    values = pd.concat(parts, ignore_index=True)
    del parts
    cuts = {}
    for section, group in values.groupby("section", sort=True):
        p33, p67 = np.percentile(group["riders"].to_numpy(dtype="float64"), [33, 67])
        cuts[str(section)] = (float(p33), float(p67))
    expected = {s for kind in DAY_TYPES for s, _ in network.operating(kind)}
    missing = sorted(expected - set(cuts))
    if missing:
        raise ValueError(f"section {missing[0]} has no operating hours left in the last "
                         f"{WEEKS} complete weeks")
    return cuts


# --- The serving table -----------------------------------------------------------


def table_bytes(table: dict) -> bytes:
    """Canonical JSON: sorted keys, no spaces, a final newline, no NaN."""
    return (json.dumps(table, sort_keys=True, separators=(",", ":"), allow_nan=False)
            + "\n").encode("utf-8")


def forecast_id(table: dict) -> str:
    """`<created_at as YYYYMMDDTHHMMSSZ>-<first 8 hex of a sha256>` (ruling R6).

    The sha256 is of `table_bytes` of the table without its `forecast_id` key, which
    can't hash itself. Every other key is covered.
    """
    created = _read_created_at(table["created_at"])
    content = {key: value for key, value in table.items() if key != "forecast_id"}
    return f"{created:%Y%m%dT%H%M%SZ}-{hashlib.sha256(table_bytes(content)).hexdigest()[:8]}"


def _read_created_at(value: object) -> datetime:
    message = "created_at must be UTC, as YYYY-MM-DDTHH:MM:SSZ"
    if not isinstance(value, str) or not _CREATED_AT.fullmatch(value):
        raise ValueError(message)
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError(message) from None


def _read_iso_date(value: object, name: str) -> date:
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        raise ValueError(f"{name} must be a date, as YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be a date, as YYYY-MM-DD") from None


def _read_meta(meta: dict) -> tuple[date, dict[date, str]]:
    """Check `meta`. Returns `data_through` and the target days with their day types."""
    if not isinstance(meta, dict) or set(meta) != set(_META):
        raise ValueError(f"meta must have exactly these keys: {', '.join(_META)}")
    if meta["forecast_type"] not in FORECAST_TYPES:
        raise ValueError(f"forecast_type must be one of {', '.join(FORECAST_TYPES)}")
    if meta["method"] not in METHODS:
        raise ValueError(f"method must be one of {', '.join(METHODS)}")
    _read_created_at(meta["created_at"])
    through = _read_iso_date(meta["data_through"], "data_through")
    if not isinstance(meta["day_types"], dict) or not meta["day_types"]:
        raise ValueError("day_types must map at least one target day to its day type")
    kinds = {}
    for text, kind in meta["day_types"].items():
        day = _read_iso_date(text, "every target day")
        if kind not in DAY_TYPES:
            raise ValueError(f"unknown day type for {day}")
        if not 0 < (day - through).days <= STALE_DAYS:
            raise ValueError(f"{day} is not 1 to {STALE_DAYS} days after data_through, "
                             f"{through}")
        kinds[day] = kind
    return through, kinds


def read_cuts(cuts: dict, sections: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """The 33rd and 67th percentiles of each of `sections`, in order, checked.

    The one reader of `thresholds` output, for the table and for the label scores
    alike. Raises ValueError if a section has none, or they aren't two finite numbers
    with the 33rd percentile at or below the 67th.
    """
    low, high = [], []
    for section in sections:
        if section not in cuts:
            raise ValueError(f"no thresholds for section {section}")
        name = f"the thresholds for {section}"
        try:
            p33, p67 = (float(p) for p in cuts[section])
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be two numbers") from None
        _check_cuts(p33, p67, name)
        low.append(p33)
        high.append(p67)
    return np.array(low, dtype="float64"), np.array(high, dtype="float64")


def _read_forecast(sections: pd.DataFrame, names: list[str],
                   kinds: dict[date, str]) -> pd.DataFrame:
    """Check the forecast's section riders: `service_date, section, service_hour, riders`."""
    days = pd.DatetimeIndex(sections["service_date"]).astype(DATE_DTYPE)
    if (days != days.normalize()).any():     # this also catches missing dates
        raise ValueError("every service_date must be a date with no time of day")
    targets = pd.DatetimeIndex(sorted(kinds)).as_unit("us")
    if not days.isin(targets).all():
        raise ValueError("sections has a date that is not one of the target days")
    if sections["section"].isna().any():
        raise ValueError("sections has a missing section")
    section = pd.Index(sections["section"]).astype("str")
    if not section.isin(names).all():
        raise ValueError("sections has a section that the network doesn't run on the "
                         "target days")
    hours = sections["service_hour"].to_numpy(dtype="float64", na_value=np.nan)
    if not np.isin(hours, np.arange(FIRST_HOUR, LAST_HOUR + 1)).all():
        raise ValueError(f"service_hour must be a whole number from {FIRST_HOUR} to {LAST_HOUR}")
    riders = sections["riders"].to_numpy(dtype="float64", na_value=np.nan)
    if not (np.isfinite(riders) & (riders >= 0)).all():
        raise ValueError("riders must be finite and not negative")
    frame = pd.DataFrame({"service_date": days, "section": section,
                          "service_hour": hours.astype("int64"), "riders": riders})
    if frame.duplicated(_CELL).any():
        raise ValueError("sections has a repeated service_date, section, service_hour")
    return frame


def _days_block(forecast: pd.DataFrame, kinds: dict[date, str], names: list[str],
                network: Network, cuts: dict) -> dict:
    """Every operating cell of every target day, with its riders and level."""
    index = {name: i for i, name in enumerate(names)}
    cells = []
    for day, kind in sorted(kinds.items()):
        for section, hour in network.operating(kind):
            cells.append((pd.Timestamp(day), section, hour))
    grid = pd.DataFrame(cells, columns=_CELL).astype(
        {"service_date": DATE_DTYPE, "section": "str", "service_hour": "int64"})
    grid = grid.merge(forecast, on=_CELL, how="left")
    riders = grid["riders"].fillna(0.0).to_numpy(dtype="float64")
    # I1: a day with no riders on its operating cells (no rows, all zero, or rows only
    # outside the operating hours) would be published as quieter with 0 riders. Refuse
    # it, so the assistant shows no estimate rather than a confident label.
    totals = pd.Series(riders).groupby(grid["service_date"].to_numpy()).sum()
    for day in sorted(kinds):
        if not totals.get(pd.Timestamp(day), 0.0) > 0:
            raise ValueError(f"the forecast has no riders on {day.isoformat()}")
    used = sorted(set(grid["section"]))
    low, high = read_cuts(cuts, used)
    position = pd.Index(used).get_indexer(grid["section"])
    codes = level_codes(riders, low[position], high[position])
    # Rounded only now, after the level is set: half a rider rounds up.
    rounded = np.floor(riders + 0.5).astype("int64")
    order = np.lexsort((grid["section"].map(index).to_numpy(),
                        grid["service_hour"].to_numpy(),
                        grid["service_date"].to_numpy()))
    days: dict[str, dict[str, list]] = {}
    dates = grid["service_date"].dt.strftime("%Y-%m-%d").to_numpy()
    sections = grid["section"].to_numpy()
    hours = grid["service_hour"].to_numpy()
    for i in order:
        days.setdefault(str(dates[i]), {}).setdefault(str(int(hours[i])), []).append(
            [index[sections[i]], int(rounded[i]), LEVELS[int(codes[i])]])
    for day in kinds:
        days.setdefault(day.isoformat(), {})
    return days


def _direct_block(network: Network, stations: list[str], names: list[str],
                  kinds: list[str]) -> dict:
    """Each pair's sections without a transfer, with minutes from boarding, by day type."""
    index = {name: i for i, name in enumerate(names)}
    out = {}
    for kind in kinds:
        pairs = {}
        for origin in stations:
            for destination in stations:
                if origin == destination:
                    continue
                found = network.direct(origin, destination, kind)
                if found is not None:
                    pairs[f"{origin}>{destination}"] = [
                        [index[section], round(float(minutes), MINUTE_DECIMALS)]
                        for section, minutes in found]
        out[kind] = pairs
    return out


def build_table(sections: pd.DataFrame, cuts: dict, network: Network, meta: dict) -> dict:
    """The serving table, JSON version 1, for the target days in `meta["day_types"]`.

    - `sections`: the forecast's section riders, with `AssignResult.sections` columns,
      on target days only. Riders outside operating cells are dropped. An operating
      cell with no row has 0 riders, but every target day needs riders on its
      operating cells.
    - `cuts`: `thresholds` from the forecast's own cutoff.
    - `meta`: exactly `forecast_type` (month_ahead or refreshed), `method` (stations or
      baseline), `data_through` (the cutoff, YYYY-MM-DD), `created_at` (UTC,
      YYYY-MM-DDTHH:MM:SSZ) and `day_types` (each target day, YYYY-MM-DD, to its day
      type). Every target day must be 1 to STALE_DAYS days after `data_through`.

    `days[date][hour]` lists `[section index, riders, level]` for every operating cell,
    sorted by section index. The level is set on the unrounded riders; riders are then
    rounded to whole numbers. `direct[day type]["A>B"]` lists `[section index, start
    minute]` for each pair with a direct pattern, for the day types in the table.
    `sections` is every section that runs on those day types, sorted, and `stations`
    every station on them, with its name. `forecast_id` is described in `forecast_id`.

    Raises ValueError for any bad input. Write it with `table_bytes`.
    """
    through, kinds = _read_meta(meta)
    used_kinds = sorted(set(kinds.values()))
    names = sorted({s for kind in used_kinds for s in network.sections(kind)})
    stations = sorted({code for name in names for code in name.split(">")})
    unknown = [code for code in stations if code not in CODE_TO_NAME]
    if unknown:
        raise ValueError(f"the network has a station that isn't a BART station: {unknown[0]}")
    forecast = _read_forecast(sections, names, kinds)
    table = {
        "version": VERSION,
        "forecast_type": meta["forecast_type"],
        "method": meta["method"],
        "data_through": through.isoformat(),
        "created_at": meta["created_at"],
        "network_sha256": network.sha256,
        "stations": {code: CODE_TO_NAME[code] for code in stations},
        "sections": names,
        "day_types": {day.isoformat(): kind for day, kind in sorted(kinds.items())},
        "days": _days_block(forecast, kinds, names, network, cuts),
        "direct": _direct_block(network, stations, names, used_kinds),
    }
    table["forecast_id"] = forecast_id(table)
    return table
