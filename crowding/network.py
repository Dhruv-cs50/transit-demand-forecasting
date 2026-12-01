"""Read the saved BART schedule, find trip paths, and spread riders over track sections.

A section is two neighbouring stations in one direction, written "FROM>TO". Section
riders are estimates worked out from the schedule. Nobody measured them.

Forecasts, the past-average baseline and the trips they are scored against all use the
same network file and `assign`, so differences between them come only from the trips.

Times are kept as whole milliseconds and turned back into minutes only in results.
Schedule times and their medians are whole or half seconds, so they convert exactly,
even when the file rounds them to six decimal places of a minute. This means equal
times compare as equal, and exact hours never spill into the next hour.
"""
from __future__ import annotations

import heapq
import json
import math
import pathlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from hashlib import sha256
from statistics import median

import numpy as np
import pandas as pd
from scipy.sparse import coo_array, csr_array

from crowding.contract import SERVICE_DAY_START_HOUR, day_type
from crowding.source import DATE_DTYPE

VERSION = 1
DAY_TYPES = ("weekday", "saturday", "sunday_holiday")
HOURS = 24
FIRST_HOUR = SERVICE_DAY_START_HOUR
LAST_HOUR = FIRST_HOUR + HOURS - 1

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
# The longest offset or transfer allowed: a whole service day, far longer than any BART
# trip. Even a path with a thousand of each stays under 2**53 ms, so it fits in int64,
# and converting it to minutes and back stays exact.
MAX_MINUTES = 24 * 60

_FIELDS = ("feed_sha256", "source_url", "published_on", "valid_from", "valid_to",
           "transfer_minutes", "patterns", "operating")
_PATTERN_FIELDS = ("id", "day_types", "stations", "offsets_min")


class NoPath(RuntimeError):
    """The schedule has no way to make a trip on that type of day."""


@dataclass(frozen=True)
class Path:
    """A trip's sections, each with the minutes from boarding until it starts."""
    sections: tuple[tuple[str, float], ...]
    total_min: float


@dataclass(frozen=True)
class _Pattern:
    id: str
    day_types: tuple[str, ...]
    stations: tuple[str, ...]
    offsets: tuple[int, ...]   # milliseconds

    @cached_property
    def sections(self) -> tuple[str, ...]:
        return tuple(f"{a}>{b}" for a, b in zip(self.stations, self.stations[1:]))


@dataclass(frozen=True, eq=False)
class _Matrix:
    """How trips on one day type spread out.

    Rows are (origin, destination, hour) and columns are (section, hour).
    """
    weights: csr_array           # milliseconds out of an hour, so shares add up exactly
    path_sections: csr_array     # 1 for each section on each row's path, from the path itself
    path_lengths: np.ndarray     # sections on each row's path, or 0 if it has no path
    clamped: np.ndarray          # milliseconds per row that moved to an edge hour


def _no_path(origin: str, destination: str, day_type: str) -> NoPath:
    # NoPath has no __init__ of its own, so worker processes can pickle it.
    return NoPath(f"no path from {origin} to {destination} on day type {day_type}")


def _ms(minutes: float) -> int:
    return round(minutes * MINUTE_MS)


def _check_day_type(value: object) -> None:
    if not isinstance(value, str) or value not in DAY_TYPES:
        raise ValueError(f"unknown day type: {value!r}")


@dataclass(frozen=True, eq=False)
class Network:
    """One version of the schedule. Create it with `load_network`.

    Paths and assignment matrices are worked out when first needed, then kept.
    """
    sha256: str                  # of the file's exact bytes
    transfer_minutes: float
    _patterns: tuple[_Pattern, ...] = field(repr=False)
    _operating: dict[str, frozenset[tuple[str, int]]] = field(repr=False)
    _paths: dict[tuple[str, str], dict[str, Path]] = field(
        default_factory=dict, init=False, repr=False)
    _matrices: dict[tuple[str, str], _Matrix] = field(
        default_factory=dict, init=False, repr=False)

    def sections(self, day_type: str) -> tuple[str, ...]:
        """Every section that runs on this day type, sorted."""
        return tuple(sorted({s for p in self._running(day_type) for s in p.sections}))

    def operating(self, day_type: str) -> set[tuple[str, int]]:
        """The (section, service hour) pairs with a scheduled departure."""
        _check_day_type(day_type)
        return set(self._operating.get(day_type, ()))

    def path(self, origin: str, destination: str, day_type: str) -> Path:
        """The quickest scheduled path, counting `transfer_minutes` for each transfer.

        Ties go to the fewest transfers, then to the earliest list of station codes. If
        those match too, the earliest list of pattern IDs wins (one ID per section),
        which also decides where to transfer.
        """
        _check_day_type(day_type)
        if origin == destination:
            raise ValueError(f"origin and destination are the same station: {origin}")
        found = self._paths_from(origin, day_type).get(destination)
        if found is None:
            raise _no_path(origin, destination, day_type)
        return found

    def direct(self, origin: str, destination: str,
               day_type: str) -> tuple[tuple[str, float], ...] | None:
        """The sections of a trip without a transfer, with minutes from boarding to each.

        Returns None if no pattern goes there directly, or if the direct patterns use
        different sections. Otherwise, each time is the median over those patterns.
        """
        routes, starts = set(), []
        for pattern in self._running(day_type):
            if origin in pattern.stations and destination in pattern.stations:
                first = pattern.stations.index(origin)
                last = pattern.stations.index(destination)
                if first < last:
                    routes.add(pattern.sections[first:last])
                    starts.append([t - pattern.offsets[first]
                                   for t in pattern.offsets[first:last]])
        if len(routes) != 1:
            return None
        return tuple((section, median(times) / MINUTE_MS)
                     for section, times in zip(routes.pop(), zip(*starts)))

    @cached_property
    def _all_stations(self) -> tuple[str, ...]:
        return tuple(sorted({s for p in self._patterns for s in p.stations}))

    @cached_property
    def _all_sections(self) -> tuple[str, ...]:
        return tuple(sorted({s for p in self._patterns for s in p.sections}))

    def _running(self, day_type: str) -> list[_Pattern]:
        _check_day_type(day_type)
        return [p for p in self._patterns if day_type in p.day_types]

    def _paths_from(self, origin: str, day_type: str) -> dict[str, Path]:
        key = (day_type, origin)
        if key not in self._paths:
            self._paths[key] = self._find_paths(origin, day_type)
        return self._paths[key]

    def _find_paths(self, origin: str, day_type: str) -> dict[str, Path]:
        """Dijkstra's algorithm from one station to all the others.

        A state is a pattern and the position just reached on it. Routes are compared in
        `path`'s order, as (time, transfers, stations, pattern ID for each section). The
        first route taken off the heap for a state is its best. Adding a section to two
        routes at the same state keeps their order, unless one station list is the start
        of the other. That needs a repeated station, and going round a loop always takes
        longer than staying on the train or changing there. So the best routes never
        repeat a station, and routes that do are skipped.
        """
        boardings = defaultdict(list)
        for pattern in self._running(day_type):
            for i, station in enumerate(pattern.stations[:-1]):
                boardings[station].append((pattern, i))
        transfer = _ms(self.transfer_minutes)

        found, done = {}, set()
        # Each entry ends with the position reached and each section's start time.
        heap = [(0, 0, (origin,), (), 0, ())]
        while heap:
            time, transfers, stations, ids, position, starts = heapq.heappop(heap)
            here = stations[-1]
            if ids:
                state = (ids[-1], position)
                if state in done:
                    continue
                done.add(state)
                if here not in found:
                    names = (f"{a}>{b}" for a, b in zip(stations, stations[1:]))
                    found[here] = Path(
                        tuple((name, t / MINUTE_MS) for name, t in zip(names, starts)),
                        time / MINUTE_MS)
            for pattern, i in boardings[here]:
                following = pattern.stations[i + 1]
                if following in stations:
                    continue
                change = bool(ids) and ids[-1] != pattern.id
                start = time + change * transfer
                heapq.heappush(heap, (
                    start + pattern.offsets[i + 1] - pattern.offsets[i], transfers + change,
                    (*stations, following), (*ids, pattern.id), i + 1, (*starts, start)))
        return found

    def _matrix(self, day_type: str, hour_meaning: str) -> _Matrix:
        key = (day_type, hour_meaning)
        if key not in self._matrices:
            self._matrices[key] = self._build_matrix(day_type, hour_meaning)
        return self._matrices[key]

    def _build_matrix(self, day_type: str, hour_meaning: str) -> _Matrix:
        station_at = {s: i for i, s in enumerate(self._all_stations)}
        section_at = {s: i for i, s in enumerate(self._all_sections)}
        n_pairs = len(station_at) ** 2
        n_rows = n_pairs * HOURS

        # One entry for each section on each pair's path.
        entries = []
        for origin in self._all_stations:
            for destination, path in self._paths_from(origin, day_type).items():
                pair = station_at[origin] * len(station_at) + station_at[destination]
                total = _ms(path.total_min)
                for section, start_min in path.sections:
                    start = _ms(start_min)
                    entries.append((pair, section_at[section],
                                    start if hour_meaning == "entry" else total - start))
        pair, section, offset = np.array(entries, dtype="int64").reshape(-1, 3).T
        whole_hours, rest = np.divmod(offset, HOUR_MS)
        direction = 1 if hour_meaning == "entry" else -1

        rows, columns, weights = [], [], []
        clamped = np.zeros(n_rows)
        for extra, share in ((0, HOUR_MS - rest), (1, rest)):
            used = share > 0   # a zero share must not count as moved
            shift = direction * (whole_hours[used] + extra)
            hour = np.arange(HOURS) + shift[:, None]
            valid = hour.clip(0, HOURS - 1)
            row = pair[used][:, None] * HOURS + np.arange(HOURS)
            column = section[used][:, None] * HOURS + valid
            weight = np.broadcast_to(share[used][:, None], hour.shape)
            moved = hour != valid
            clamped += np.bincount(row[moved], weights=weight[moved], minlength=n_rows)
            rows.append(row.ravel())
            columns.append(column.ravel())
            weights.append(weight.ravel())
        # Converting to CSR adds together shares that ended up in the same hour.
        matrix = coo_array(
            (np.concatenate(weights).astype("float64"),
             (np.concatenate(rows), np.concatenate(columns))),
            shape=(n_rows, len(section_at) * HOURS)).tocsr()
        every_hour = (pair[:, None] * HOURS + np.arange(HOURS)).ravel()
        path_sections = coo_array(
            (np.ones(len(every_hour)), (every_hour, np.repeat(section, HOURS))),
            shape=(n_rows, len(section_at))).tocsr()
        return _Matrix(matrix, path_sections, path_sections.sum(axis=1), clamped)


# --- Reading the file --------------------------------------------------------


def _is_minutes(value: object) -> bool:
    # This comparison also rejects NaN, infinity and integers too big to be floats.
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= MAX_MINUTES)


def _check_fields(data: object, fields: tuple[str, ...], name: str) -> None:
    if not isinstance(data, dict):
        raise ValueError(f"{name} is not a JSON object")
    missing = [f for f in fields if f not in data]
    if missing:
        raise ValueError(f"{name} is missing {', '.join(missing)}")


def _read_date(data: dict, name: str) -> date:
    try:
        return date.fromisoformat(data[name])
    except (TypeError, ValueError):
        raise ValueError(f"{name} is not an ISO date: {data[name]!r}") from None


def _check_details(data: dict) -> None:
    for name in ("feed_sha256", "source_url"):
        if not isinstance(data[name], str):
            raise ValueError(f"{name} is not text")
    if data["published_on"] is not None:
        _read_date(data, "published_on")
    if _read_date(data, "valid_from") > _read_date(data, "valid_to"):
        raise ValueError("valid_from is after valid_to")
    if not _is_minutes(data["transfer_minutes"]):
        raise ValueError(f"transfer_minutes must be a number from 0 to {MAX_MINUTES}")


def _read_pattern(data: object) -> _Pattern:
    _check_fields(data, _PATTERN_FIELDS, "a pattern")
    name, days, stations, offsets = (data[f] for f in _PATTERN_FIELDS)
    if not isinstance(name, str) or not name:
        raise ValueError(f"pattern id is not text: {name!r}")
    if not all(isinstance(values, list) for values in (days, stations, offsets)):
        raise ValueError(f"pattern {name}: day_types, stations and offsets_min must be lists")
    if not days:
        raise ValueError(f"pattern {name} has no day type")
    for day in days:
        _check_day_type(day)
    if not all(isinstance(s, str) and s and ">" not in s for s in stations):
        raise ValueError(f"pattern {name} has a station code that is empty, not text, "
                         "or contains '>'")
    if len(stations) < 2:
        raise ValueError(f"pattern {name} needs at least 2 stations")
    if len(set(stations)) != len(stations):
        raise ValueError(f"pattern {name} repeats a station")
    if len(offsets) != len(stations):
        raise ValueError(f"pattern {name} has {len(stations)} stations but "
                         f"{len(offsets)} offsets")
    if not all(_is_minutes(m) for m in offsets):
        raise ValueError(f"pattern {name}: offsets must be numbers from 0 to {MAX_MINUTES}")
    if offsets[0] != 0:
        raise ValueError(f"pattern {name}: offsets must start at 0")
    times = tuple(_ms(m) for m in offsets)
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError(f"pattern {name}: offsets must keep increasing, by at least "
                         "a millisecond")
    return _Pattern(name, tuple(days), tuple(stations), times)


def _read_operating(data: object, patterns: tuple[_Pattern, ...],
                    ) -> dict[str, frozenset[tuple[str, int]]]:
    _check_fields(data, (), "operating")
    out = {}
    for day, hours_by_section in data.items():
        _check_day_type(day)
        _check_fields(hours_by_section, (), f"operating {day}")
        known = {s for p in patterns if day in p.day_types for s in p.sections}
        for section, hours in hours_by_section.items():
            if section not in known:
                raise ValueError(f"operating section {section} is not in any {day} pattern")
            if not isinstance(hours, list) or not all(
                    type(h) is int and FIRST_HOUR <= h <= LAST_HOUR for h in hours):
                raise ValueError(f"operating {day} {section}: every hour must be a whole "
                                 f"number from {FIRST_HOUR} to {LAST_HOUR}")
        out[day] = frozenset((s, h) for s, hours in hours_by_section.items() for h in hours)
    return out


def load_network(path: pathlib.Path) -> Network:
    """Read and check a network file. Raises ValueError if it cannot be used."""
    path = pathlib.Path(path)
    content = path.read_bytes()
    try:
        data = json.loads(content)
        _check_fields(data, ("version",), "the file")
        # `type` rather than `isinstance`, because True is also an int and equals 1.
        if type(data["version"]) is not int or data["version"] != VERSION:
            raise ValueError(f"version is {data['version']!r}, expected {VERSION}")
        _check_fields(data, _FIELDS, "the file")
        _check_details(data)
        if not isinstance(data["patterns"], list) or not data["patterns"]:
            raise ValueError("patterns must be a list with at least one pattern")
        patterns = tuple(_read_pattern(p) for p in data["patterns"])
        ids = [p.id for p in patterns]
        if len(set(ids)) != len(ids):
            raise ValueError("a pattern id is used twice")
        operating = _read_operating(data["operating"], patterns)
    except ValueError as e:   # includes bad JSON and bad UTF-8
        raise ValueError(f"cannot use {path}: {e}") from e
    return Network(sha256(content).hexdigest(), data["transfer_minutes"], patterns, operating)


# --- Assignment --------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class AssignResult:
    """Estimated riders on each section in each hour, with counts for checking.

    - `sections`: `service_date`, `section`, `service_hour` and `riders`. It is sorted by
      the first three and has one row for each combination that has any riders.
    - `same_station`: riders whose origin and destination match. They use no section.
    - `clamped`: **rider-sections** moved to hour 3 or 26 because their estimated hour
      was outside 3..26. A rider moved on two of their sections counts twice, so this
      can be more than the number of riders.
    - `unassigned`: whether riders were lost or added anywhere between the trips and
      `sections`, worked out one date at a time (see `_count_unassigned`). Losses and
      extras are never subtracted from each other.
      - **0:** nothing was lost or added. With whole riders, a correct run gives exactly
        0. With fractions, floating-point rounding can leave a tiny value of either sign.
      - **Positive:** riders were lost. There may be extra riders too, but they don't
        reduce the number.
      - **Negative:** riders were added or repeated, and none were lost beyond rounding.
        A value that isn't a finite number counts as one extra rider-section.

      Rider-sections become riders using each date's average path length. Losing every
      section of a path counts each rider once, and losing half of them counts half of
      each rider. Extra riders on dates with no trips, or on unknown dates, have no path
      length, so their rider-sections are counted as riders. The check doesn't test
      whether the schedule or the matrix put riders in the right **hour**.
    """
    sections: pd.DataFrame
    same_station: float
    clamped: float
    unassigned: float


def _read_numbers(column: pd.Series) -> np.ndarray:
    return column.to_numpy(dtype="float64", na_value=np.nan)


def _read_days(column: pd.Series) -> tuple[np.ndarray, pd.DatetimeIndex]:
    """Each row's position in the sorted list of unique service dates, and that list."""
    positions, unique = pd.factorize(column, sort=True)
    days = pd.DatetimeIndex(unique).astype(DATE_DTYPE)
    if (positions < 0).any() or (days != days.normalize()).any():
        raise ValueError("every service_date must be a date with no time of day")
    return positions, days


def _read_stations(column: pd.Series, stations: tuple[str, ...]) -> np.ndarray:
    """Each row's position in `stations`, or -1 if it is missing or unknown.

    Looks up each distinct value once, so text and category columns are both fast.
    """
    positions, unique = pd.factorize(column)
    known = pd.Index(stations).get_indexer(pd.Index(unique).astype(str))
    return np.append(known, -1)[positions]   # position -1 (missing) picks the extra -1


def _multiply(by_day: csr_array, weights: csr_array) -> np.ndarray:
    """Rider-milliseconds for each day, by (section, hour)."""
    return (by_day @ weights).toarray()


def _make_table(totals: np.ndarray, days: pd.DatetimeIndex,
                sections: tuple[str, ...]) -> pd.DataFrame:
    # Days, sections and hours are already in order, so the rows come out sorted.
    row, cell = np.nonzero(totals)
    section, hour = np.divmod(cell, HOURS)
    return pd.DataFrame({
        "service_date": days[row],
        "section": pd.Index(sections, dtype="str").take(section),
        "service_hour": (hour + FIRST_HOUR).astype("int64"),
        "riders": totals[row, cell],
    })


def _matrix_gaps(matrix: _Matrix) -> tuple[np.ndarray, np.ndarray]:
    """For each matrix row, how many of its path's sections are missing or extra."""
    n_cells = matrix.weights.shape[1]
    section_of_cell = csr_array(
        (np.ones(n_cells), np.arange(n_cells) // HOURS, np.arange(n_cells + 1)))
    # Divide the NumPy sums, not the sparse matrix. SciPy would multiply it by
    # 1 / HOUR_MS instead, which isn't exact.
    gap = matrix.path_sections * HOUR_MS - matrix.weights @ section_of_cell
    return (gap.maximum(0).sum(axis=1) / HOUR_MS,
            (-gap).maximum(0).sum(axis=1) / HOUR_MS)


def _read_table(table: pd.DataFrame, days: pd.DatetimeIndex,
                sections: tuple[str, ...]) -> np.ndarray:
    """Riders in the finished table, by day and then by (section, hour).

    The last row is for unknown dates. The last column is for unknown sections or hours,
    and for rows that repeat an earlier one. Neither should ever hold riders, so they
    ignore minus signs and their rows can't cancel out. A value that isn't finite counts
    as 0 in its own cell and as 1 extra in the last column.
    """
    n_cells = len(sections) * HOURS
    day = days.get_indexer(pd.DatetimeIndex(table["service_date"]))
    section = pd.Index(sections, dtype="str").get_indexer(table["section"])
    hour = table["service_hour"].to_numpy() - FIRST_HOUR
    known = (section >= 0) & (hour >= 0) & (hour < HOURS)
    cell = np.where(known, section * HOURS + hour, n_cells)
    repeated = pd.Series(day * (n_cells + 1) + cell).duplicated().to_numpy()
    cell[repeated] = n_cells
    riders = _read_numbers(table["riders"])
    finite = np.isfinite(riders)
    riders = np.where(finite, riders, 0)
    unexpected = (day < 0) | (cell == n_cells)
    riders[unexpected] = np.abs(riders[unexpected])
    found = np.zeros((len(days) + 1, n_cells + 1))
    np.add.at(found, (day, cell), riders)   # an unknown date is -1, which is the last row
    np.add.at(found, (day, n_cells), ~finite)
    return found


def _count_unassigned(table: pd.DataFrame, network: Network, hour_meaning: str,
                      days: pd.DatetimeIndex, kinds: np.ndarray, row_days: np.ndarray,
                      row_slots: np.ndarray, row_riders: np.ndarray,
                      missing: float) -> float:
    """Work out `AssignResult.unassigned` from the trip rows and the finished table.

    The trip rows need a path and must be sorted by date. `missing` is the number of
    riders in neither these rows nor `same_station`. Each date is checked on its own:
    - In the matrix, every path must put one full hour's share on each of its sections.
    - Each table cell must match what the trip rows and the matrix give. This is worked
      out again here, without `assign`'s summed trips or output. A cell is one section
      and hour on one date, so a change in one can't cancel a change in another.

    These never count the same loss twice: the matrix is compared with the paths, and
    the table with the matrix.
    """
    found = _read_table(table, days, network._all_sections)
    unexpected = float(found[-1].sum())   # on unknown dates
    lost, extra = [max(missing, 0.0)], [max(-missing, 0.0), unexpected]   # riders
    ends = np.searchsorted(row_days, np.arange(len(days) + 1))
    gaps = {}
    for i, kind in enumerate(kinds):
        today = slice(ends[i], ends[i + 1])
        expected = np.zeros(found.shape[1])
        matrix_short = matrix_over = 0.0   # rider-sections
        riders_per_section = 1.0
        if ends[i] < ends[i + 1]:
            matrix = network._matrix(kind, hour_meaning)
            if kind not in gaps:
                gaps[kind] = _matrix_gaps(matrix)
            trips = np.bincount(row_slots[today], weights=row_riders[today],
                                minlength=len(matrix.path_lengths))
            matrix_short, matrix_over = (trips @ gap for gap in gaps[kind])
            expected[:-1] = matrix.weights.T @ trips / HOUR_MS
            riders_per_section = trips.sum() / (trips @ matrix.path_lengths)
        gap = expected - found[i]
        lost.append((matrix_short + gap.clip(min=0).sum()) * riders_per_section)
        extra.append((matrix_over + (-gap).clip(min=0).sum()) * riders_per_section)
    total_lost, total_extra = math.fsum(lost), math.fsum(extra)

    # Fractional riders can leave a little rounding on both sides. Ignore it when
    # choosing the sign, but never round the returned number to 0.
    rounding = 1e-10 * row_riders.sum()
    if total_extra > total_lost and total_lost <= rounding:
        return -total_extra
    return total_lost


def assign(trips: pd.DataFrame, network: Network, cfg: dict) -> AssignResult:
    """Spread trips over the sections and hours they travel through.

    Needs `service_date`, `origin`, `destination`, `service_hour` and `riders`. Riders
    can be fractions. They are spread evenly over their entry or exit hour, whichever
    `source_contract.hour_meaning` says, then moved by the scheduled time to or from
    each section. The results are estimates, not measured crowding.

    Raises NoPath if any riders made a trip that has no path. Rows with no riders don't
    need a path. Row order never affects the result, not even in the last decimal place.
    """
    hour_meaning = cfg["source_contract"]["hour_meaning"]
    if hour_meaning not in ("entry", "exit"):
        raise ValueError(f"unknown hour_meaning: {hour_meaning!r}")
    if cfg["transfer_minutes"] != network.transfer_minutes:
        raise ValueError(f"transfer_minutes is {cfg['transfer_minutes']} in the settings but "
                         f"{network.transfer_minutes} in the network")
    riders = _read_numbers(trips["riders"])
    if not (np.isfinite(riders) & (riders >= 0)).all():
        raise ValueError("riders must be finite and not negative")
    hours = _read_numbers(trips["service_hour"])
    if not ((hours >= FIRST_HOUR) & (hours <= LAST_HOUR) & (hours == np.floor(hours))).all():
        raise ValueError(f"service_hour must be a whole number from {FIRST_HOUR} to {LAST_HOUR}")
    day, days = _read_days(trips["service_date"])
    kinds = np.array([day_type(d.date(), cfg) for d in days], dtype=object)

    stations, sections = network._all_stations, network._all_sections
    origin = _read_stations(trips["origin"], stations)
    destination = _read_stations(trips["destination"], stations)
    unknown = (riders > 0) & ((origin < 0) | (destination < 0))
    if unknown.any():
        raise _no_path(*min(
            (str(o), str(d), kind) for o, d, kind in zip(
                trips["origin"][unknown], trips["destination"][unknown], kinds[day[unknown]])))
    same_station = math.fsum(riders[(riders > 0) & (origin == destination)])

    # Add up the riders for each (day, origin, destination, hour). `slot` is the matrix
    # row. Sorting by riders as well makes repeated keys add up in a fixed order.
    travels = (riders > 0) & (origin != destination)
    n_slots = len(stations) ** 2 * HOURS
    pair = origin[travels] * len(stations) + destination[travels]
    slot = pair * HOURS + hours[travels].astype("int64") - FIRST_HOUR
    key = day[travels] * n_slots + slot
    travelling = riders[travels]
    order = np.lexsort((travelling, key))
    key = key[order]
    first = np.flatnonzero(np.diff(key, prepend=-1))   # where each new key starts
    key_day, key_slot = np.divmod(key[first], n_slots)
    by_day = csr_array(
        (np.add.reduceat(travelling[order], first), key_slot,
         np.searchsorted(key_day, np.arange(len(days) + 1))),
        shape=(len(days), n_slots))

    totals = np.zeros((len(days), len(sections) * HOURS))
    clamped = []
    for kind in DAY_TYPES:
        rows = np.flatnonzero(kinds == kind)
        used = by_day[rows].sum(axis=0)
        slots = np.flatnonzero(used)
        if not len(slots):
            continue
        matrix = network._matrix(kind, hour_meaning)
        lengths = matrix.path_lengths[slots]
        if not lengths.all():
            o, d = divmod(int(slots[lengths == 0][0]) // HOURS, len(stations))
            raise _no_path(stations[o], stations[d], kind)
        totals[rows] = _multiply(by_day[rows], matrix.weights) / HOUR_MS
        clamped.extend(used[slots] * matrix.clamped[slots])

    table = _make_table(totals, days, sections)
    # Check against the trip rows, using their own dates and not `by_day`. Sorting again
    # by date is quick, and it means a mistake in `key` can't also affect the check.
    rows = order[np.argsort(day[travels][order], kind="stable")]
    missing = math.fsum(riders) - same_station - float(travelling[rows].sum())
    unassigned = _count_unassigned(table, network, hour_meaning, days, kinds,
                                   day[travels][rows], slot[rows], travelling[rows], missing)
    return AssignResult(table, same_station, math.fsum(clamped) / HOUR_MS, unassigned)
