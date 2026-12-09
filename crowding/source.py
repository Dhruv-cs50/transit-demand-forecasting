"""Check BART's hourly files, store them by service month, and read them back without leaks.

The raw format is an assumption (configs/crowding.yaml, source_contract).
Raw file -> `normalise` -> `combine` -> `write_months` -> `History`.

For the full data, use `combine_and_write` instead of `combine` and `write_months`.
For tables from `normalise`, it gives the same results but holds only one yearly table
at a time.

Model code must read ridership only through `History`.

Trip frames have TRIP_COLUMNS. Dates are midnight datetime64[us]. Stations are
two-letter codes in one fixed category type, which keeps millions of rows small.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.csv as pa_csv

from crowding.contract import SERVICE_DAY_START_HOUR, month_days
from machine_learning_files.bart_stations import API_TO_CODE, CODES

log = logging.getLogger(__name__)

DateMeaning = Literal["calendar", "service"]

TRIP_COLUMNS = ["calendar_date", "service_date", "origin", "destination",
                "service_hour", "riders"]
DATE_DTYPE = "datetime64[us]"
# Sorted, so sorting by category is the same as sorting by the code's text.
STATION_DTYPE = pd.CategoricalDtype(sorted(CODES))

# Bytes of raw CSV per chunk (about 600,000 rows). Tests make it small.
BLOCK_BYTES = 1 << 24

_ONE_DAY = np.timedelta64(1, "D")
_BLANKS = {"", "nan", "null", "none", "n/a"}
_NUMBER = re.compile(r"[+-]?[0-9]+(\.[0-9]*)?")
_STATION = re.compile(r"(?=.*[A-Za-z])[A-Za-z0-9]{4}")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# The start of Arrow's wrong-field-count message. The raw row comes after it.
_WRONG_LENGTH = re.compile(r"CSV parse error: Expected ([0-9]+) columns, got ([0-9]+):")
# When one chunk has several faults, the first check listed here is reported.
_VALUE_CHECKS = ("columns", "unreadable", "station", "negative")


class SourceError(RuntimeError):
    """Source data failed a check. The message starts with the check's name.

    It never contains a raw field value. Library errors can quote raw rows, so
    raise this after the `except` block ends. `from None` is not enough, because
    it leaves the library error in `__context__`.
    """


class LeakError(RuntimeError):
    """Something asked for ridership from after the cutoff."""


@dataclass(frozen=True)
class MonthInfo:
    content_sha256: str       # full service days only
    body_sha256: str          # every service day except the month's last
    last_day_complete: bool


def _check_meaning(date_meaning: str) -> None:
    if date_meaning not in ("calendar", "service"):
        raise ValueError(f"unknown date_meaning: {date_meaning!r}")


# --- Raw files ---------------------------------------------------------------


def _read_chunks(raw: Path, columns: list[str], has_header: bool) -> Iterator[pa.RecordBatch]:
    """Yield chunks of text columns. Rows must have exactly the expected number of fields."""
    # No invalid_row_handler: pyarrow decodes the row before calling it. If the row is not
    # UTF-8, that error cannot be caught here and reaches sys.unraisablehook.
    failure = wrong_length = None
    text = pa.dictionary(pa.int32(), pa.string())
    with (gzip.open if raw.suffix == ".gz" else open)(raw, "rb") as f:
        try:
            reader = pa_csv.open_csv(
                f,
                read_options=pa_csv.ReadOptions(
                    column_names=None if has_header else columns, block_size=BLOCK_BYTES),
                convert_options=pa_csv.ConvertOptions(
                    column_types={c: text for c in columns}, strings_can_be_null=False))
            _check_header(reader.schema, columns, raw.name)
            yield from reader
        except (pa.ArrowInvalid, EOFError, gzip.BadGzipFile, zlib.error) as e:
            # Keep only the type and field counts: the message can quote raw data.
            failure = type(e).__name__
            if match := _WRONG_LENGTH.match(str(e)):
                wrong_length = match.groups()
    if wrong_length:
        expected, actual = wrong_length
        raise SourceError(f"columns {raw.name}: a row has {actual} fields, expected {expected}")
    if failure:
        raise SourceError(f"unreadable {raw.name}: cannot read the file ({failure})")


def _check_header(schema: pa.Schema, columns: list[str], name: str) -> None:
    """Never quote the header: if it is missing, its names are the first row of data."""
    try:
        found = schema.names
    except UnicodeDecodeError:   # its `.object` holds raw bytes, so raise after this block
        found = None
    if found is None:
        raise SourceError(f"columns {name}: header is not valid UTF-8")
    if found == columns:
        return
    missing = [c for c in columns if c not in found]
    if missing:
        raise SourceError(f"columns {name}: header is missing {', '.join(missing)}")
    if len(found) != len(columns):
        raise SourceError(f"columns {name}: header has {len(found)} fields, "
                          f"expected {len(columns)}")
    raise SourceError(f"columns {name}: header columns are not in the expected order")


def _parse_value(column: str, text: str) -> tuple[object, str | None]:
    """Return (value, None), or (None, name of the failed check).

    `columns` means the text is clearly not this column's type:
    - date: a number of up to four digits, or a station code
    - hour and riders: text that is not a number
    - origin and destination: not four letters and digits with at least one letter
    Blanks (including NaN and NULL) and other bad values are `unreadable`.
    """
    if text.strip().lower() in _BLANKS:
        return None, "unreadable"
    if column == "date":
        if _ISO_DATE.fullmatch(text):
            try:
                return np.datetime64(date.fromisoformat(text), "us"), None
            except ValueError:
                return None, "unreadable"
        other_type = _STATION.fullmatch(text) or (_NUMBER.fullmatch(text) and len(text) <= 4)
        return None, "columns" if other_type else "unreadable"
    if column in ("origin", "destination"):
        if text in API_TO_CODE:
            return STATION_DTYPE.categories.get_loc(API_TO_CODE[text]), None
        return None, "station" if _STATION.fullmatch(text) else "columns"
    if not _NUMBER.fullmatch(text):
        return None, "columns"
    if not re.fullmatch(r"-?[0-9]{1,15}", text):   # a fraction, or too big for int64
        return None, "unreadable"
    value = int(text)
    if column == "hour":
        return (value, None) if 0 <= value <= 23 else (None, "unreadable")
    return (value, None) if value >= 0 else (None, "negative")


def _parse_chunk(chunk: pa.RecordBatch, name: str, rows_before: int) -> pd.DataFrame:
    """Parse each distinct value once, then spread the results over the rows.

    Errors count data rows from 1 and skip the header and empty lines.
    """
    parsed, faults = {}, {}
    for column, cells in zip(chunk.schema.names, chunk.columns):
        values, positions = [], cells.indices.to_numpy()
        for i, text in enumerate(cells.dictionary.to_pylist()):
            value, check = _parse_value(column, text)
            values.append(value)
            if check:
                faults.setdefault(check, {}).setdefault(column, []).append(i)
        parsed[column] = (values, positions)
    for check in _VALUE_CHECKS:
        if check in faults:
            column, bad = next(iter(faults[check].items()))
            first = int(np.isin(parsed[column][1], bad).argmax())
            raise SourceError(f"{check} {name}: {len(bad)} distinct bad {column} values in this "
                              f"chunk, first at data row {rows_before + first + 1}")

    out = {}
    for column, (values, positions) in parsed.items():
        dtype = DATE_DTYPE if column == "date" else "int64"
        rows = np.array(values, dtype=dtype)[positions]
        if column in ("origin", "destination"):
            rows = pd.Categorical.from_codes(rows, dtype=STATION_DTYPE)
        out[column] = rows
    return pd.DataFrame(out)


def _add_service_slots(rows: pd.DataFrame, date_meaning: DateMeaning) -> pd.DataFrame:
    """Vectorised `contract.service_slot`, which also works out the calendar date."""
    source_date = rows["date"].to_numpy()
    hour = rows["hour"].to_numpy()
    after_midnight = hour < SERVICE_DAY_START_HOUR
    shift = after_midnight * _ONE_DAY
    if date_meaning == "calendar":
        calendar_date, service_date = source_date, source_date - shift
    else:
        calendar_date, service_date = source_date + shift, source_date
    return pd.DataFrame({
        "calendar_date": calendar_date, "service_date": service_date,
        "origin": rows["origin"], "destination": rows["destination"],
        "service_hour": hour + 24 * after_midnight, "riders": rows["riders"],
    })[TRIP_COLUMNS]


def _check_dates(source_dates: pd.Series, name: str, as_of: date) -> None:
    """Check dates across the whole network, so one quiet station is not a gap."""
    present = pd.DatetimeIndex(source_dates.unique())
    first, last = present.min(), present.max()
    if last > pd.Timestamp(as_of):
        raise SourceError(f"future_date {name}: has {last.date()}, after {as_of}")
    missing = pd.date_range(first, last).difference(present)
    if len(missing):
        raise SourceError(f"missing_date {name}: {len(missing)} missing between {first.date()} "
                          f"and {last.date()}, first {missing[0].date()}")


def _count_duplicates(trips: pd.DataFrame) -> int:
    # (service date, service hour) and the source's (date, hour) match one to one,
    # so this also finds repeated source keys. One integer per row keeps it small.
    n = len(STATION_DTYPE.categories)
    key = trips["service_date"].to_numpy().astype("datetime64[D]").astype("int64")
    key = key * 32 + trips["service_hour"].to_numpy()
    key = key * n + trips["origin"].cat.codes.to_numpy()
    key = key * n + trips["destination"].cat.codes.to_numpy()
    return int(pd.Series(key).duplicated().sum())


def _check_duplicates(repeats: int, name: str) -> None:
    if repeats:
        raise SourceError(f"duplicate {name}: {repeats} rows repeat an earlier "
                          "(date, hour, origin, destination)")


def normalise(raw: Path, cfg: dict, as_of: date) -> pd.DataFrame:
    """Check one raw .csv or .csv.gz file and return its trips (TRIP_COLUMNS).

    Rows from service days before `history_start` are left out. Their counts are in
    `.attrs` as `dropped_rows` and `dropped_riders`, and in the log.
    """
    raw = Path(raw)
    contract = cfg["source_contract"]
    date_meaning = contract["date_meaning"]
    _check_meaning(date_meaning)

    chunks, row_count = [], 0
    for chunk in _read_chunks(raw, contract["columns"], contract["has_header"]):
        chunks.append(_parse_chunk(chunk, raw.name, row_count))
        row_count += chunk.num_rows
    if not row_count:
        raise SourceError(f"unreadable {raw.name}: no rows")
    rows = pd.concat(chunks, ignore_index=True)
    del chunks
    _check_dates(rows["date"], raw.name, as_of)
    trips = _add_service_slots(rows, date_meaning)
    del rows
    _check_duplicates(_count_duplicates(trips), raw.name)

    early = trips["service_date"] < pd.Timestamp(cfg["history_start"])
    dropped = {"dropped_rows": int(early.sum()),
               "dropped_riders": int(trips.loc[early, "riders"].sum())}
    log.info("%s: left out %d rows (%d riders) from service days before %s", raw.name,
             dropped["dropped_rows"], dropped["dropped_riders"], cfg["history_start"])
    trips = trips[~early].reset_index(drop=True)
    trips.attrs = dropped
    return trips


def _with_trip_types(trips: pd.DataFrame) -> pd.DataFrame:
    """Give a frame the standard columns and types, with no attrs."""
    for column in ("origin", "destination"):
        unknown = set(trips[column].unique()) - set(CODES)
        if unknown:
            raise SourceError(f"station {len(unknown)} unknown {column} codes")
    out = trips[TRIP_COLUMNS].astype({
        "calendar_date": DATE_DTYPE, "service_date": DATE_DTYPE,
        "origin": STATION_DTYPE, "destination": STATION_DTYPE})
    out.attrs = {}   # pandas would save attrs in parquet files
    return out


def combine(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """Join the yearly files. Do this before `write_months`.

    This holds every table at once, so use `combine_and_write` for the full data.

    December 31's 12-3 AM trips are in the next year's calendar-dated file. The
    per-file drop counts are not carried over.
    """
    trips = pd.concat([_with_trip_types(f) for f in frames], ignore_index=True)
    _check_duplicates(_count_duplicates(trips), "across files")
    return trips


# --- Stored months -----------------------------------------------------------


def _write_atomic(path: Path, write: Callable[[Path], object]) -> None:
    """Write to a temporary file next to `path`, then move it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        write(tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_meta(root: Path) -> dict | None:
    """Read `date_meaning` and the `last_day_complete` flags, or None if there is no file."""
    path = root / "meta.json"
    if not path.exists():
        return None
    try:
        meta = json.loads(path.read_text())
    except ValueError:
        meta = None
    if isinstance(meta, dict):
        meta.setdefault("last_day_complete", {})
        if (meta.get("date_meaning") in ("calendar", "service")
                and isinstance(meta["last_day_complete"], dict)):
            return meta
    raise SourceError(f"meta {path} is not valid")


def _write_meta(root: Path, meta: dict) -> None:
    text = json.dumps(meta, indent=2, sort_keys=True) + "\n"
    _write_atomic(root / "meta.json", lambda tmp: tmp.write_text(text))


def _csv_bytes(rows: pd.DataFrame) -> bytes:
    return rows.to_csv(index=False, header=False, date_format="%Y-%m-%d",
                       lineterminator="\n").encode("utf-8")


def _month_info(rows: pd.DataFrame, last_day: date, last_day_complete: bool) -> MonthInfo:
    """Hash rows that are already sorted, with the last service day at the end."""
    is_last = rows["service_date"] == pd.Timestamp(last_day)
    digest = hashlib.sha256(_csv_bytes(rows[~is_last]))
    body = digest.hexdigest()
    if last_day_complete:
        digest.update(_csv_bytes(rows[is_last]))
    return MonthInfo(digest.hexdigest(), body, last_day_complete)


def _check_meta(root: Path, date_meaning: DateMeaning) -> dict | None:
    """Return `_read_meta(root)`, after checking that it has the same date meaning."""
    _check_meaning(date_meaning)
    meta = _read_meta(root)
    if meta and meta["date_meaning"] != date_meaning:
        raise SourceError(f"meta {root} holds {meta['date_meaning']}-dated months, "
                          f"not {date_meaning}")
    return meta


def _source_dates(trips: pd.DataFrame, date_meaning: DateMeaning) -> pd.Series:
    """The different dates in the source's own date column."""
    return trips["calendar_date" if date_meaning == "calendar" else "service_date"
                 ].drop_duplicates()


def _days_and_months(source_dates: Iterable[pd.Timestamp]) -> tuple[set[date], list[str]]:
    days = {stamp.date() for stamp in source_dates}
    return days, sorted({f"{day:%Y-%m}" for day in days})


def _write_each_month(root: Path, meta: dict | None, date_meaning: DateMeaning,
                      source_dates: Iterable[pd.Timestamp],
                      trips_for: Callable[[str], pd.DataFrame],
                      ) -> Iterator[tuple[str, MonthInfo]]:
    """Write each month whose source dates are all present. Yield it once it's written.

    Check every input first, because this changes `root`. `trips_for(month)` returns
    checked trips. It must include all of that month's rows, and can include others.
    """
    if meta is None:
        # Written first, so months never exist without their date meaning.
        meta = {"date_meaning": date_meaning, "last_day_complete": {}}
        _write_meta(root, meta)
    flags = meta["last_day_complete"]

    present, months = _days_and_months(source_dates)
    for month in months:
        days = month_days(month)
        if not present.issuperset(days):
            log.info("%s not written: %d of its dates are missing", month,
                     len(set(days) - present))
            continue
        trips = trips_for(month)
        in_month = trips["service_date"].between(pd.Timestamp(days[0]), pd.Timestamp(days[-1]))
        rows = trips[in_month].sort_values(
            ["service_date", "service_hour", "origin", "destination"])
        complete = date_meaning == "service" or days[-1] + timedelta(days=1) in present
        info = _month_info(rows, days[-1], complete)
        if not complete:
            flags[month] = False
            _write_meta(root, meta)
        _write_atomic(root / "trips" / f"{month}.parquet",
                      lambda tmp: rows.to_parquet(tmp, index=False))
        if complete:
            flags[month] = True
            _write_meta(root, meta)
        yield month, info


def write_months(trips: pd.DataFrame, root: Path, *,
                 date_meaning: DateMeaning) -> dict[str, MonthInfo]:
    """Write `trips/YYYY-MM.parquet` for each service month whose source dates are all present.

    Returns only the months written. Never deletes a month. Each file is replaced in
    one step, so a failed write leaves the old version in place.

    meta.json keeps each month's `last_day_complete`. A flag becomes false before its
    month file is replaced, and true only afterwards. If a run fails at any point, a
    true flag still means that the month file on disk is complete.
    """
    root = Path(root)
    meta = _check_meta(root, date_meaning)
    trips = _with_trip_types(trips)
    return dict(_write_each_month(root, meta, date_meaning, _source_dates(trips, date_meaning),
                                  lambda month: trips))


def _save_by_month(trips: pd.DataFrame, folder: Path, name: str) -> None:
    """Save the rows as `<folder>/<service month>/<name>.parquet`."""
    # Integers, so rows without a date form a group too. Their month is "NaT".
    months = trips["service_date"].to_numpy().astype("datetime64[M]").astype("int64")
    for month in pd.unique(months):
        path = folder / str(np.datetime64(int(month), "M")) / f"{name}.parquet"
        path.parent.mkdir(exist_ok=True)
        trips[months == month].to_parquet(path, index=False)


def combine_and_write(frames: Iterable[pd.DataFrame], root: Path, *,
                      date_meaning: DateMeaning) -> dict[str, MonthInfo]:
    """For tables from `normalise`, same as `combine` then `write_months`, one at a time.

    Those tables have integer riders, and service hours 3-26 with none missing. Other
    tables may give different results, and this does not check for that.

    Pass a generator that doesn't keep its tables. Rows wait on disk, by service month,
    in a private temporary folder. It is removed at the end, even after an error.

    `root` changes only after every table has been checked. No tables is a ValueError.
    """
    root = Path(root)
    _check_meta(root, date_meaning)   # fail before the slow part
    source_dates: set[pd.Timestamp] = set()
    empty = []   # a 0-row copy of each table, so each month gets the types `combine` would give
    with tempfile.TemporaryDirectory(prefix="crowding-") as tmp:
        folder = Path(tmp)

        def trips_for(month: str) -> pd.DataFrame:
            parts = [_with_trip_types(pd.read_parquet(path))
                     for path in sorted((folder / month).glob("*.parquet"))]
            return pd.concat(empty + parts, ignore_index=True)

        # `enumerate` and `zip` would keep the last table while the next one is read.
        for table in frames:
            trips = _with_trip_types(table)
            del table
            source_dates.update(_source_dates(trips, date_meaning))
            _save_by_month(trips, folder, str(len(empty)))
            empty.append(trips.iloc[:0].copy())
            del trips
        if not empty:
            raise ValueError("combine_and_write needs at least one table")
        # Duplicates always share a month, because `normalise` only allows valid hours.
        _check_duplicates(sum(_count_duplicates(trips_for(path.name))
                              for path in folder.iterdir()), "across files")

        # Read meta.json again: its flags may have changed while the tables were read.
        meta = _check_meta(root, date_meaning)
        _days_and_months(source_dates)   # a bad date fails here, before `root` changes
        written = {}
        for month, info in _write_each_month(root, meta, date_meaning, source_dates, trips_for):
            written[month] = info
            shutil.rmtree(folder / month, ignore_errors=True)   # may not exist
    return written


def station_days(trips: pd.DataFrame, days: list[date]) -> pd.DataFrame:
    """Riders starting at each of the 50 stations on each service day, with gaps as 0."""
    stamps = pd.DatetimeIndex(days).as_unit("us")
    totals = (trips[trips["service_date"].isin(stamps)]
              .groupby(["service_date", "origin"], observed=True)["riders"].sum()
              .reset_index().astype({"origin": str})
              .set_index(["service_date", "origin"])["riders"])
    every = pd.MultiIndex.from_product([stamps, CODES], names=["service_date", "station"])
    return totals.reindex(every, fill_value=0).reset_index()


# --- History -----------------------------------------------------------------


def _days_between(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


_STATION_COLUMNS = ("origin", "destination")


def _pack(trips: pd.DataFrame) -> pd.DataFrame:
    """Store every column as a category: about 7 bytes a row instead of 34.

    Pass only rows that are already filtered. The categories are built from them, so they
    can't hold later values. The station columns already have the fixed STATION_DTYPE.
    """
    return pd.DataFrame({
        column: trips[column].array if column in _STATION_COLUMNS
        else pd.Categorical(trips[column]).remove_unused_categories()
        for column in TRIP_COLUMNS})


def _unpack(month: pd.DataFrame, rows: np.ndarray) -> pd.DataFrame:
    """These rows (a boolean mask) of a packed month, with the types they were read with."""
    out = {}
    for column in TRIP_COLUMNS:
        values = month[column].array[rows]
        out[column] = values if column in _STATION_COLUMNS else values.astype(
            values.categories.dtype)
    return pd.DataFrame(out)


def _riders_by_day(trips: pd.DataFrame) -> pd.DataFrame:
    """Riders by service date and origin: all that `station_days` needs."""
    return (trips.groupby(["service_date", "origin"], observed=True)["riders"].sum()
            .reset_index())


@dataclass(frozen=True, eq=False)
class History:
    """Ridership as known at a cutoff. Create it with `History.until`.

    Later rows and the open day are filtered out while the files are read, so this
    object never holds them. It keeps no path, so it cannot read more later.

    Each month is kept packed (see `_pack`), and `trips` unpacks only the rows asked for.
    For tables from `normalise`, results are the same as joining every month into one
    table, as this used to do. Others can differ: `-0.0` riders come back as `0.0`, and
    errors from adding up daily riders are raised by `until`.
    """
    cutoff: date
    last_full_day: date
    _first_day: date = field(repr=False)
    _months: tuple[pd.DataFrame, ...] = field(repr=False)   # packed, in month order
    _empty: pd.DataFrame = field(repr=False)    # no rows, with the joined table's types
    _daily: pd.DataFrame = field(repr=False)    # `_riders_by_day` of each month, joined

    @classmethod
    def until(cls, root: Path, cutoff: date) -> History:
        root = Path(root)
        meta = _read_meta(root)
        if meta is None:
            raise SourceError(f"meta {root / 'meta.json'} does not exist")
        stored = sorted(p.stem for p in (root / "trips").glob(
            "[0-9][0-9][0-9][0-9]-[0-9][0-9].parquet"))
        last_month = f"{cutoff:%Y-%m}"
        if not stored or last_month < stored[0]:
            raise SourceError(f"missing_month no stored months up to {last_month}")
        months = [str(m) for m in pd.period_range(stored[0], last_month, freq="M")]
        missing = sorted(set(months) - set(stored))
        if missing:
            raise SourceError(f"missing_month {', '.join(missing)}")

        last_full_day = cutoff
        filters = []
        if meta["date_meaning"] == "calendar":
            # Only the cutoff's own month may have an open last day.
            still_open = [m for m in months[:-1] if meta["last_day_complete"].get(m) is not True]
            if still_open:
                raise SourceError(f"open_day {', '.join(still_open)}: last day is not known to "
                                  "be complete; combine the yearly files before writing months")
            # The cutoff day's 12-3 AM trips are dated the next day, so it is still open.
            last_full_day = cutoff - timedelta(days=1)
            filters.append(("calendar_date", "<=", pd.Timestamp(cutoff)))
        filters.append(("service_date", "<=", pd.Timestamp(last_full_day)))
        # One month is unpacked at a time. `del` frees it before the next one is read.
        packed, empty, daily = [], [], []
        for month in months:
            trips = _with_trip_types(pd.read_parquet(root / "trips" / f"{month}.parquet",
                                                     columns=TRIP_COLUMNS, filters=filters))
            packed.append(_pack(trips))
            daily.append(_riders_by_day(trips))
            del trips
            # No rows, from the packed month: a file's own category lists can't come along.
            empty.append(_unpack(packed[-1], np.zeros(len(packed[-1]), dtype=bool)))
            # Arrow keeps freed read buffers for reuse. On 12 made-up months, releasing them
            # lowered the peak footprint from 522 to 480 MB, and the footprint after `until`
            # from 499 to 389-398 MB. No test checks this.
            pa.default_memory_pool().release_unused()
        # Joining the months used to give every column one type for all of them.
        joined = pd.concat(empty, ignore_index=True)
        for i, template in enumerate(empty):
            if template["riders"].dtype != joined["riders"].dtype:
                # Sum this month's riders in the joined type, as before. Rare: `normalise`
                # always gives int64.
                rows = _unpack(packed[i], np.ones(len(packed[i]), dtype=bool))
                rows["riders"] = pd.concat([joined["riders"], rows["riders"]],
                                           ignore_index=True)
                daily[i] = _riders_by_day(rows)
                del rows
        return cls(cutoff, last_full_day, month_days(months[0])[0], tuple(packed), joined,
                   pd.concat(daily, ignore_index=True))

    @property
    def first_day(self) -> date:
        """The first stored service day."""
        return self._first_day

    def trips(self, start: date, end: date) -> pd.DataFrame:
        """Trips on service days from `start` to `end`, inclusive, without the open day."""
        if max(start, end) > self.cutoff:
            raise LeakError(f"asked for {start} to {end}, but the cutoff is {self.cutoff}")
        parts = []
        for month in self._months:
            # By the dates in the month, not its file name: a file can hold any month's rows.
            days = month["service_date"].array
            wanted = np.flatnonzero((days.categories >= pd.Timestamp(start))
                                    & (days.categories <= pd.Timestamp(end)))
            if len(wanted):
                parts.append(_unpack(month, np.isin(days.codes, wanted)))
        # Always join with `_empty`, so every column gets the type it had in the joined table.
        return pd.concat([self._empty, *parts], ignore_index=True)

    def station_days(self) -> pd.DataFrame:
        """Station-day riders from the first stored day to `last_full_day`."""
        return station_days(self._daily, _days_between(self._first_day, self.last_full_day))

    def complete_weeks(self, n: int) -> list[date]:
        """Every day in the last `n` full Monday-Sunday weeks, oldest first."""
        if n < 1:
            raise ValueError(f"n must be at least 1, got {n}")
        sunday = self.last_full_day - timedelta(days=(self.last_full_day.weekday() + 1) % 7)
        monday = sunday - timedelta(days=7 * n - 1)
        if monday < self._first_day:
            raise ValueError(f"fewer than {n} complete weeks between {self._first_day} "
                             f"and {self.last_full_day}")
        return _days_between(monday, sunday)
