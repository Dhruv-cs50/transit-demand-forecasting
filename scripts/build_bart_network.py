"""
scripts/build_bart_network.py
─────────────────────────────
Turns a BART GTFS schedule (zip) into the network.json file that crowding/network.py
reads. It only needs the standard library, and it never downloads anything.

    python scripts/build_bart_network.py --gtfs ZIP --source-url URL \\
        --published-on YYYY-MM-DD|unknown --out PATH [--transfer-minutes 5]

Dates: for each day type (Monday-Friday, Saturday and Sunday), find the most common set
of active services in the feed's valid dates, including calendar_dates.txt exceptions.
Use the earliest date with that set, or with any set that ties with it, and only the
trips that run on that date.

Patterns: keep a list of stops if it makes up at least 5% of the trips for its route,
direction and day type. Offsets are minutes after the first departure. Each is the
median departure, except the last station, which uses the median arrival. Patterns
with the same stations and offsets become one, whatever their route or day type. Its
ID comes from its stations and offsets, so the rest of the feed can't change it.

Operating hours: for each section of a kept pattern, every service hour (3..26) with a
departure by any trip that day. If a trip first departs before 03:00, it belongs to the
night before, so 24 hours are added to all of its times.

Output: the same zip and options always give the same bytes. The file is only replaced
once the new one is complete. Any problem with the feed exits 1 and leaves it alone.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import zipfile
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from statistics import median

# When this runs as a script, sys.path[0] is scripts/, so add the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from machine_learning_files.bart_stations import API_TO_CODE, CODES  # noqa: E402

DAY_TYPES = {"weekday": range(5), "saturday": (5,), "sunday_holiday": (6,)}
WEEKDAY_COLUMNS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
FIRST_HOUR, LAST_HOUR = 3, 26
MIN_SHARE_PERCENT = 5


class BuildError(Exception):
    """The feed can't be turned into a network."""


@dataclass
class Trip:
    id: str
    route: str
    direction: str
    service: str
    # (station code, arrival, departure) for each stop. Times are in seconds.
    stops: list[tuple[str, int, int]] = field(default_factory=list)

    @property
    def stations(self) -> tuple[str, ...]:
        return tuple(station for station, _, _ in self.stops)


# --- Reading GTFS files ------------------------------------------------------


def read_table(feed: zipfile.ZipFile, name: str, columns: tuple[str, ...] = (),
               optional: bool = False) -> list[dict[str, str]]:
    """Read one file's rows as text. A missing optional file has no rows."""
    if name not in feed.namelist():
        if optional:
            return []
        raise BuildError(f"{name} is missing")
    try:
        reader = csv.reader(io.StringIO(feed.read(name).decode("utf-8-sig"), newline=""))
        lines = [[cell.strip() for cell in line] for line in reader if line]
    except (UnicodeDecodeError, csv.Error) as e:
        raise BuildError(f"cannot read {name}: {e}") from e
    header, rows = (lines[0], lines[1:]) if lines else ([], [])
    for column in columns:
        if column not in header:
            raise BuildError(f"{name} has no column {column}")
    for row in rows:
        if len(row) != len(header):
            raise BuildError(f"{name} has a row with {len(row)} fields, expected {len(header)}")
    return [dict(zip(header, row)) for row in rows]


def parse_date(text: str, where: str) -> date:
    if re.fullmatch(r"[0-9]{8}", text):
        try:
            return datetime.strptime(text, "%Y%m%d").date()
        except ValueError:
            pass
    raise BuildError(f"{where}: {text!r} is not a date (YYYYMMDD)")


def parse_time(row: dict[str, str], column: str) -> int:
    """Seconds since the start of the GTFS service date. Can be past 24:00."""
    where = f"stop_times.txt trip {row['trip_id']} stop {row['stop_sequence']}"
    if not row[column]:
        raise BuildError(f"{where} has no {column}")
    match = re.fullmatch(r"([0-9]{1,2}):([0-5][0-9]):([0-5][0-9])", row[column])
    if not match:
        raise BuildError(f"{where}: {column} {row[column]!r} is not a time")
    hours, minutes, seconds = map(int, match.groups())
    return hours * 3600 + minutes * 60 + seconds


# --- Choosing dates ----------------------------------------------------------


class Calendar:
    """Which services run on each date, and which dates the feed is valid for."""

    def __init__(self, feed: zipfile.ZipFile) -> None:
        self.weekly = [
            (row["service_id"], {i for i, c in enumerate(WEEKDAY_COLUMNS) if row[c] == "1"},
             parse_date(row["start_date"], "calendar.txt"),
             parse_date(row["end_date"], "calendar.txt"))
            for row in read_table(
                feed, "calendar.txt",
                ("service_id", *WEEKDAY_COLUMNS, "start_date", "end_date"), optional=True)]
        self.added, self.removed = defaultdict(set), defaultdict(set)
        for row in read_table(feed, "calendar_dates.txt",
                              ("service_id", "date", "exception_type"), optional=True):
            if row["exception_type"] not in ("1", "2"):
                raise BuildError("calendar_dates.txt: exception_type must be 1 or 2, "
                                 f"not {row['exception_type']!r}")
            changes = self.added if row["exception_type"] == "1" else self.removed
            changes[parse_date(row["date"], "calendar_dates.txt")].add(row["service_id"])
        if not self.weekly and not self.added:
            raise BuildError("no services in calendar.txt or calendar_dates.txt")

        info = next(iter(read_table(feed, "feed_info.txt", optional=True)), {})
        first, last = info.get("feed_start_date"), info.get("feed_end_date")
        self.valid_from = parse_date(first, "feed_info.txt") if first else min(
            [start for _, _, start, _ in self.weekly] + list(self.added))
        self.valid_to = parse_date(last, "feed_info.txt") if last else max(
            [end for _, _, _, end in self.weekly] + list(self.added))
        if self.valid_from > self.valid_to:
            raise BuildError(f"the feed's first valid date, {self.valid_from}, is after "
                             f"its last, {self.valid_to}")

    def services(self, day: date) -> frozenset[str]:
        weekly = {service for service, weekdays, start, end in self.weekly
                  if start <= day <= end and day.weekday() in weekdays}
        return frozenset((weekly | self.added.get(day, set())) - self.removed.get(day, set()))

    def typical_date(self, day_type: str) -> date:
        """The date with the most common set of services, or the earliest if tied."""
        days = [self.valid_from + timedelta(days=i)
                for i in range((self.valid_to - self.valid_from).days + 1)]
        services = {d: self.services(d) for d in days if d.weekday() in DAY_TYPES[day_type]}
        if not services:
            raise BuildError(f"no {day_type} date from {self.valid_from} to {self.valid_to}")
        counts = Counter(services.values())
        return min(services, key=lambda d: (-counts[services[d]], d))


# --- Reading trips -----------------------------------------------------------


def map_stops(feed: zipfile.ZipFile, used: set[str]) -> dict[str, str]:
    """Map each used stop ID to its station's two-letter code."""
    stops = {row["stop_id"]: row for row in read_table(feed, "stops.txt", ("stop_id",))}
    codes, unmapped = {}, []
    for stop_id in sorted(used):
        parent = stops.get(stop_id, {}).get("parent_station")
        station = stops.get(parent or stop_id, {})
        api_codes = (station.get("stop_code", "").upper(),
                     station.get("stop_id", "").upper().removeprefix("PLACE_"))
        code = next((API_TO_CODE[c] for c in api_codes if c in API_TO_CODE), None)
        if code is None:
            unmapped.append(stop_id)
        else:
            codes[stop_id] = code
    if unmapped:
        raise BuildError(f"cannot match {len(unmapped)} stops to a BART station: "
                         f"{', '.join(unmapped)}")
    return codes


def read_trips(feed: zipfile.ZipFile, services: set[str]) -> list[Trip]:
    """Read the trips on these services. Stops are checked on every trip in the feed."""
    trips = {}
    for row in read_table(feed, "trips.txt", ("route_id", "service_id", "trip_id")):
        if row["trip_id"] in trips:
            raise BuildError(f"trips.txt: trip {row['trip_id']} is listed twice")
        trips[row["trip_id"]] = Trip(row["trip_id"], row["route_id"],
                                     row.get("direction_id", ""), row["service_id"])

    stop_times = read_table(feed, "stop_times.txt", (
        "trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"))
    codes = map_stops(feed, {row["stop_id"] for row in stop_times})
    rows_by_trip = defaultdict(dict)
    for row in stop_times:
        trip_id, sequence = row["trip_id"], row["stop_sequence"]
        if trip_id not in trips:
            raise BuildError(f"stop_times.txt uses unknown trip {trip_id}")
        if not re.fullmatch(r"[0-9]+", sequence) or int(sequence) in rows_by_trip[trip_id]:
            raise BuildError(f"stop_times.txt trip {trip_id}: stop_sequence {sequence!r} "
                             "is not a whole number or is used twice")
        rows_by_trip[trip_id][int(sequence)] = row

    running = [trip for trip in trips.values() if trip.service in services]
    for trip in running:
        for _, row in sorted(rows_by_trip[trip.id].items()):
            trip.stops.append((codes[row["stop_id"]], parse_time(row, "arrival_time"),
                               parse_time(row, "departure_time")))
        if len(trip.stops) < 2:
            raise BuildError(f"trip {trip.id} needs at least 2 stops")
        times = [time for _, arrival, departure in trip.stops for time in (arrival, departure)]
        if any(a > b for a, b in pairwise(times)):
            raise BuildError(f"trip {trip.id}: its times go backwards")
    return running


# --- Building the network ----------------------------------------------------


def to_minutes(seconds: float) -> int | float:
    """Whole minutes as an int, so they are written as 10 rather than 10.0.

    Six decimal places are precise enough for network.py to recover half seconds exactly.
    """
    minutes = round(seconds / 60, 6)
    return int(minutes) if minutes == int(minutes) else minutes


def median_offsets(trips: list[Trip]) -> tuple[int | float, ...]:
    """Median minutes to each departure, and to the last station's arrival."""
    times = []
    for trip in trips:
        start = trip.stops[0][2]
        times.append([departure - start for _, _, departure in trip.stops[:-1]]
                     + [trip.stops[-1][1] - start])
    offsets = tuple(to_minutes(median(stop)) for stop in zip(*times))
    if any(a >= b for a, b in pairwise(offsets)):
        raise BuildError(f"pattern {'-'.join(trips[0].stations)}: the median times "
                         "don't keep increasing")
    return offsets


def departure_hours(trip: Trip) -> list[tuple[str, int]]:
    """Each section the trip runs on, and the service hour when it departs."""
    shift = 24 * 3600 if trip.stops[0][2] < FIRST_HOUR * 3600 else 0
    out = []
    for (station, _, departure), following in zip(trip.stops, trip.stations[1:]):
        hour = (departure + shift) // 3600
        if hour > LAST_HOUR:
            raise BuildError(f"trip {trip.id} leaves {station} after hour {LAST_HOUR}")
        out.append((f"{station}>{following}", hour))
    return out


def pattern_id(stations: tuple[str, ...], offsets: tuple[int | float, ...]) -> str:
    content = json.dumps([stations, offsets], separators=(",", ":"))
    return f"{stations[0]}-{stations[-1]}-{hashlib.sha256(content.encode()).hexdigest()[:12]}"


def build_network(feed: zipfile.ZipFile) -> dict:
    """Everything in network.json that comes from the feed's contents."""
    if read_table(feed, "frequencies.txt", optional=True):
        raise BuildError("frequencies.txt has rows, and this script can't use them")
    calendar = Calendar(feed)
    dates = {day_type: calendar.typical_date(day_type) for day_type in DAY_TYPES}
    trips = read_trips(feed, {s for day in dates.values() for s in calendar.services(day)})

    patterns = defaultdict(list)   # (stations, offsets) -> day types
    operating = {}
    for day_type, day in dates.items():
        services = calendar.services(day)
        today = [trip for trip in trips if trip.service in services]
        if not today:
            raise BuildError(f"no trips run on {day}, the date chosen for {day_type}")
        print(f"{day_type}: {len(today)} trips on {day}")

        groups = defaultdict(lambda: defaultdict(list))
        hours = defaultdict(set)
        for trip in today:
            groups[trip.route, trip.direction][trip.stations].append(trip)
            for section, hour in departure_hours(trip):
                hours[section].add(hour)
        kept = set()
        for group in groups.values():
            total = sum(len(same) for same in group.values())
            for stations, same in group.items():
                if len(same) * 100 < total * MIN_SHARE_PERCENT:
                    continue
                if len(set(stations)) != len(stations):
                    raise BuildError(f"pattern {'-'.join(stations)} repeats a station")
                kept.add((stations, median_offsets(same)))
        for key in kept:
            patterns[key].append(day_type)
        sections = {f"{a}>{b}" for stations, _ in kept for a, b in pairwise(stations)}
        operating[day_type] = {section: sorted(hours[section]) for section in sections}

    missing = set(CODES) - {station for stations, _ in patterns for station in stations}
    if missing:
        raise BuildError(f"the network needs all {len(CODES)} stations, but these are "
                         f"missing: {', '.join(sorted(missing))}")
    return {
        "valid_from": calendar.valid_from.isoformat(),
        "valid_to": calendar.valid_to.isoformat(),
        "patterns": sorted(
            ({"id": pattern_id(stations, offsets), "day_types": day_types,
              "stations": stations, "offsets_min": offsets}
             for (stations, offsets), day_types in patterns.items()),
            key=lambda pattern: pattern["id"]),
        "operating": operating,
    }


def write_atomic(path: Path, content: bytes) -> None:
    """Write a temporary file next to `path`, then move it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(content)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# --- Command line ------------------------------------------------------------


def published_on(text: str) -> str | None:
    if text == "unknown":
        return None
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(text)
    return date.fromisoformat(text).isoformat()


def transfer_minutes(text: str) -> int | float:
    minutes = float(text)
    if not math.isfinite(minutes) or minutes < 0:
        raise ValueError(text)
    return int(minutes) if minutes == int(minutes) else minutes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build network.json from a BART GTFS zip.")
    parser.add_argument("--gtfs", type=Path, required=True, metavar="ZIP")
    parser.add_argument("--source-url", required=True, metavar="URL",
                        help="where the zip came from (recorded, never opened)")
    parser.add_argument("--published-on", type=published_on, required=True, metavar="DATE",
                        help="when the schedule was published: YYYY-MM-DD, or 'unknown'")
    parser.add_argument("--transfer-minutes", type=transfer_minutes, default=5,
                        metavar="MINUTES", help="time to change trains (default: 5)")
    parser.add_argument("--out", type=Path, required=True, metavar="PATH")
    args = parser.parse_args(argv)

    try:
        content = args.gtfs.read_bytes()   # read once, so the hash matches what is parsed
        with zipfile.ZipFile(io.BytesIO(content)) as feed:
            network = build_network(feed)
        network |= {
            "version": 1,
            "feed_sha256": hashlib.sha256(content).hexdigest(),
            "source_url": args.source_url,
            "published_on": args.published_on,
            "transfer_minutes": args.transfer_minutes,
        }
        text = json.dumps(network, indent=2, sort_keys=True) + "\n"
        write_atomic(args.out, text.encode())
    except (BuildError, OSError, zipfile.BadZipFile, zlib.error) as e:
        print(f"ERROR: cannot build {args.out} from {args.gtfs}: {e}", file=sys.stderr)
        return 1
    print(f"Wrote {args.out} with {len(network['patterns'])} patterns")
    return 0


if __name__ == "__main__":
    sys.exit(main())
