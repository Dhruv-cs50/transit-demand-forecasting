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
        entries, lengths = [], np.zeros(n_pairs, dtype="int64")
        for origin in self._all_stations:
            for destination, path in self._paths_from(origin, day_type).items():
                pair = station_at[origin] * len(station_at) + station_at[destination]
                lengths[pair] = len(path.sections)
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
        return _Matrix(matrix, np.repeat(lengths, HOURS), clamped)


# --- Reading the file --------------------------------------------------------


def _is_number(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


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
    if not _is_number(data["transfer_minutes"]) or data["transfer_minutes"] < 0:
        raise ValueError("transfer_minutes must be a number, 0 or more")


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
    if not all(_is_number(m) for m in offsets):
        raise ValueError(f"pattern {name}: offsets must be finite numbers")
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
        if data["version"] != VERSION:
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
    - `unassigned`: riders in, minus same-station riders, minus the riders the matrix
      actually places on sections. The last figure averages what it places over every
      section of each path, so a loss on any section shows up. The result must be 0,
      except for floating-point rounding when riders are fractions.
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
    placed, clamped = [], []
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
        totals[rows] = (by_day[rows] @ matrix.weights).toarray() / HOUR_MS
        in_matrix = matrix.weights.sum(axis=1)[slots]
        placed.extend(used[slots] * in_matrix / (lengths * HOUR_MS))
        clamped.extend(used[slots] * matrix.clamped[slots])

    # Days, sections and hours are already in order, so the rows come out sorted.
    row, cell = np.nonzero(totals)
    section, hour = np.divmod(cell, HOURS)
    table = pd.DataFrame({
        "service_date": days[row],
        "section": pd.Index(sections, dtype="str").take(section),
        "service_hour": (hour + FIRST_HOUR).astype("int64"),
        "riders": totals[row, cell],
    })
    return AssignResult(table, same_station, math.fsum(clamped) / HOUR_MS,
                        math.fsum(riders) - same_station - math.fsum(placed))
