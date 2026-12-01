"""Estimate riders on each track section by hour, in two ways that can be compared.

- **Station method:** `split` spreads daily station forecasts over hours and destinations
  using past `shares`. `section_forecast` then assigns them to sections.
- **Past average:** `baseline_sections` averages recent comparable days.

Both read ridership only through `History`. Both, and the reconstructed actuals they are
scored against, go through `reconstruct` with the network they are given. Section riders
are estimates from the schedule. Nobody measured them.
"""
from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import date, timedelta

import numpy as np
import pandas as pd

from crowding.contract import day_type
from crowding.network import (
    DAY_TYPES,
    FIRST_HOUR,
    HOURS,
    LAST_HOUR,
    AssignResult,
    Network,
    assign,
)
from crowding.source import DATE_DTYPE, STATION_DTYPE, TRIP_COLUMNS, History
from crowding.stations import comparable_days_for

# How close each origin and day type's shares must be to adding up to 1, and how many
# fractional riders `assign` may lose or add for each rider.
TOLERANCE = 1e-9
# Days of trips to read at once. Reading the whole history at once would copy all of it.
READ_DAYS = 28

_STATIONS = STATION_DTYPE.categories
_KINDS = sorted(DAY_TYPES)
_SHARE_KEYS = ["origin", "day_type", "service_hour", "destination"]
_ONE_DAY = timedelta(days=1)


class NoShares(RuntimeError):
    """A station has riders, but there are no shares to split them with."""

    def __init__(self, origin: str) -> None:
        super().__init__(origin)
        self.origin = origin

    def __str__(self) -> str:
        return f"no shares for riders from {self.origin}"


class UnassignedRiders(RuntimeError):
    """Riders were lost or added between the trips and the sections."""


# --- Reading history ---------------------------------------------------------


def _read_in_parts(history: History, first: date, last: date) -> Iterator[pd.DataFrame]:
    while first <= last:
        end = min(first + timedelta(days=READ_DAYS - 1), last)
        yield history.trips(first, end)
        first = end + _ONE_DAY


def _read_days(history: History, days: list[date]) -> pd.DataFrame:
    """Trips on exactly these sorted days. Each run of consecutive days is one read."""
    wanted = set(days)
    starts = [day for day in days if day - _ONE_DAY not in wanted]
    ends = [day for day in days if day + _ONE_DAY not in wanted]
    return pd.concat([history.trips(start, end) for start, end in zip(starts, ends)],
                     ignore_index=True)


# --- The station method ------------------------------------------------------


def shares(history: History, weeks: int, alpha: float, cfg: dict) -> pd.DataFrame:
    """How each station's riders split over hours and destinations, by day type.

    Uses the last `weeks` complete weeks. A day type with no riders from a station in
    those weeks uses that station's riders on all day types. Then `alpha` is added to
    every cell (an hour and destination) that had riders from that station on any day
    from `history_start` to the last full day.

    Returns `origin`, `day_type`, `service_hour`, `destination` and `share`, sorted, with
    only positive shares. Covers every station with riders since `history_start`. Raises
    NoShares if one of them had no riders in those weeks.
    """
    if not (math.isfinite(alpha) and alpha >= 0):
        raise ValueError(f"alpha must be finite and not negative, got {alpha}")
    days = history.complete_weeks(weeks)
    start = pd.Timestamp(cfg["history_start"]).date()
    if days[0] < start:
        raise ValueError(f"the last {weeks} complete weeks start on {days[0]}, before "
                         f"history_start, {start}")

    counts, seen = _count_riders(history, days, max(start, history.first_day), cfg)
    origins = np.flatnonzero(seen.any(axis=1))
    counts, seen = counts[origins], seen[origins]
    all_types = counts.sum(axis=1, keepdims=True)
    empty = ~all_types.any(axis=(1, 2))
    if empty.any():
        raise NoShares(_STATIONS[origins[empty][0]])
    counts = np.where(counts.any(axis=2, keepdims=True), counts, all_types)
    counts += alpha * seen[:, None, :]
    table = counts / counts.sum(axis=2, keepdims=True)

    # Stations, day types and cells are already in order, so the rows come out sorted.
    origin, kind, cell = np.nonzero(table)
    hour, destination = np.divmod(cell, len(_STATIONS))
    names = _STATIONS.astype("str")
    return pd.DataFrame({
        "origin": names.take(origins[origin]),
        "day_type": pd.Index(_KINDS, dtype="str").take(kind),
        "service_hour": hour + FIRST_HOUR,
        "destination": names.take(destination),
        "share": table[origin, kind, cell]})


def _count_riders(history: History, days: list[date], start: date,
                  cfg: dict) -> tuple[np.ndarray, np.ndarray]:
    """Riders on `days` by (origin, day type, cell), and whether each (origin, cell) had
    any riders from `start` to the last full day.

    `days` must be consecutive and on or after `start`. A cell is an hour and destination.
    """
    kind_of_day = np.array([_KINDS.index(day_type(day, cfg)) for day in days])
    n_stations = len(_STATIONS)
    counts = np.zeros((n_stations, len(_KINDS), HOURS * n_stations))
    seen = np.zeros((n_stations, HOURS * n_stations), dtype=bool)
    for trips in _read_in_parts(history, start, history.last_full_day):
        riders = trips["riders"].to_numpy()
        origin = trips["origin"].cat.codes.to_numpy()
        cell = ((trips["service_hour"].to_numpy() - FIRST_HOUR) * n_stations
                + trips["destination"].cat.codes.to_numpy())
        used = riders > 0
        seen[origin[used], cell[used]] = True

        day = (trips["service_date"] - pd.Timestamp(days[0])).dt.days.to_numpy()
        counted = (day >= 0) & (day < len(days))
        key = np.ravel_multi_index(
            (origin[counted], kind_of_day[day[counted]], cell[counted]), counts.shape)
        # Whole riders add up exactly, so row order can't change the totals.
        counts += np.bincount(key, weights=riders[counted],
                              minlength=counts.size).reshape(counts.shape)
    return counts, seen


def split(stations: pd.DataFrame, shares: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Split daily station riders into trips, with fractional riders.

    `stations` needs `service_date`, `station` and `riders`. `shares` needs the columns
    that `shares()` returns. Returns TRIP_COLUMNS with Task 2's types, sorted by service
    date, origin, hour and destination. Raises NoShares if a station has riders but no
    shares for that day type. Station-days with no riders are left out.
    """
    cells = _read_shares(shares)
    rows = _read_station_days(stations)
    rows = rows[rows["total"] > 0]
    kinds = {stamp: day_type(stamp.date(), cfg) for stamp in rows["service_date"].unique()}
    rows = rows.assign(day_type=rows["service_date"].map(kinds).astype("str"))

    # Both tables are sorted, and a left merge keeps their order.
    trips = rows.merge(cells, on=["origin", "day_type"], how="left")
    missing = trips["share"].isna()
    if missing.any():
        raise NoShares(min(trips.loc[missing, "origin"]))
    after_midnight = trips["service_hour"].to_numpy() >= 24
    trips["calendar_date"] = trips["service_date"] + after_midnight * np.timedelta64(1, "D")
    trips["riders"] = trips["total"] * trips["share"]
    return trips[TRIP_COLUMNS].astype({"service_hour": "int64"})


def _read_amounts(column: pd.Series) -> np.ndarray:
    amounts = column.to_numpy(dtype="float64", na_value=np.nan)
    if not (np.isfinite(amounts) & (amounts >= 0)).all():
        raise ValueError(f"{column.name} must be finite and not negative")
    return amounts


def _read_stations(column: pd.Series) -> pd.Categorical:
    codes = _STATIONS.get_indexer(pd.Index(column).astype("str"))
    if (codes < 0).any():
        raise ValueError(f"{column.name} has a missing or unknown station")
    return pd.Categorical.from_codes(codes, dtype=STATION_DTYPE)


def _read_station_days(stations: pd.DataFrame) -> pd.DataFrame:
    """Check and sort the station-days. Riders are in `total`."""
    days = pd.DatetimeIndex(stations["service_date"]).astype(DATE_DTYPE)
    if (days != days.normalize()).any():   # this also catches missing dates
        raise ValueError("every service_date must be a date with no time of day")
    rows = pd.DataFrame({"service_date": days, "origin": _read_stations(stations["station"]),
                         "total": _read_amounts(stations["riders"])})
    if rows.duplicated(["service_date", "origin"]).any():
        raise ValueError("stations has a duplicate station-day")
    return rows.sort_values(["service_date", "origin"], ignore_index=True)


def _read_shares(shares: pd.DataFrame) -> pd.DataFrame:
    """Check and sort the shares, then remove any rounding from their totals."""
    hours = shares["service_hour"].to_numpy(dtype="float64", na_value=np.nan)
    if not np.isin(hours, np.arange(FIRST_HOUR, LAST_HOUR + 1)).all():
        raise ValueError(f"service_hour must be a whole number from {FIRST_HOUR} to {LAST_HOUR}")
    cells = pd.DataFrame({
        "origin": _read_stations(shares["origin"]),
        "day_type": pd.Index(shares["day_type"]).astype("str"),
        "service_hour": hours.astype("int64"),
        "destination": _read_stations(shares["destination"]),
        "share": _read_amounts(shares["share"])})
    if cells.duplicated(_SHARE_KEYS).any():
        raise ValueError("shares has a duplicate cell")
    cells = cells.sort_values(_SHARE_KEYS, ignore_index=True)
    totals = cells.groupby(["origin", "day_type"], observed=True)["share"].transform("sum")
    if ((totals - 1).abs() > TOLERANCE).any():
        raise ValueError("shares must add up to 1 for each origin and day type")
    # An allowed gap is bigger than rounding, so without this it would change the riders.
    cells["share"] /= totals
    return cells


def section_forecast(stations: pd.DataFrame, shares: pd.DataFrame, network: Network,
                     cfg: dict) -> AssignResult:
    """Estimate section riders from daily station riders. See `split` and `reconstruct`."""
    return reconstruct(split(stations, shares, cfg), network, cfg)


# --- Shared by every method --------------------------------------------------


def reconstruct(trips: pd.DataFrame, network: Network, cfg: dict) -> AssignResult:
    """Run `assign`, and raise UnassignedRiders if any riders were lost or added.

    The forecast and the baseline use this. Use it for the reconstructed actuals too.
    Whole riders must be assigned exactly. Fractional riders can have a little rounding.
    """
    result = assign(trips, network, cfg)
    riders = trips["riders"].to_numpy(dtype="float64")
    whole = (riders == np.floor(riders)).all()
    limit = 0.0 if whole else TOLERANCE * max(1.0, riders.sum())
    if not abs(result.unassigned) <= limit:   # written this way so NaN fails too
        raise UnassignedRiders("riders were lost or added while assigning them to sections")
    return result


# --- The past average --------------------------------------------------------


def baseline_sections(history: History, days: list[date], n: int, network: Network,
                      cfg: dict) -> pd.DataFrame:
    """Average section riders over each day's `n` comparable days.

    Uses `baseline_stations`' rules for days. Missing cells count as 0, and cells that are
    0 on every comparable day are left out. Returns the same columns, types and order as
    `AssignResult.sections`.
    """
    past = comparable_days_for(history, days, n, cfg)
    needed = sorted({day for group in past.values() for day in group})
    found = reconstruct(_read_days(history, needed), network, cfg).sections
    pairs = pd.DataFrame(
        [(target, day) for target, group in past.items() for day in group],
        columns=["target", "service_date"]).astype(DATE_DTYPE)
    totals = (pairs.merge(found, on="service_date")
              .groupby(["target", "section", "service_hour"], as_index=False)["riders"].sum())
    totals["riders"] /= n   # not a mean, which would skip days without the cell
    return totals.rename(columns={"target": "service_date"})
