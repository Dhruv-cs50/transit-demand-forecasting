"""A copy of `History` as it was before S12-05c, for comparisons only.

It holds every month as one big table. The tests check that the compact `History` gives
exactly the same results. Nothing outside the tests may use this.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from crowding.contract import month_days
from crowding.source import (
    TRIP_COLUMNS,
    LeakError,
    SourceError,
    _read_meta,
    _with_trip_types,
    station_days,
)


def _days_between(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


@dataclass(frozen=True, eq=False)
class OldHistory:
    cutoff: date
    last_full_day: date
    _first_day: date = field(repr=False)
    _trips: pd.DataFrame = field(repr=False)

    @classmethod
    def until(cls, root: Path, cutoff: date) -> OldHistory:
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
            still_open = [m for m in months[:-1] if meta["last_day_complete"].get(m) is not True]
            if still_open:
                raise SourceError(f"open_day {', '.join(still_open)}: last day is not known to "
                                  "be complete; combine the yearly files before writing months")
            last_full_day = cutoff - timedelta(days=1)
            filters.append(("calendar_date", "<=", pd.Timestamp(cutoff)))
        filters.append(("service_date", "<=", pd.Timestamp(last_full_day)))
        trips = pd.concat(
            [_with_trip_types(pd.read_parquet(root / "trips" / f"{month}.parquet",
                                              columns=TRIP_COLUMNS, filters=filters))
             for month in months], ignore_index=True)
        return cls(cutoff, last_full_day, month_days(months[0])[0], trips)

    @property
    def first_day(self) -> date:
        return self._first_day

    def trips(self, start: date, end: date) -> pd.DataFrame:
        if max(start, end) > self.cutoff:
            raise LeakError(f"asked for {start} to {end}, but the cutoff is {self.cutoff}")
        wanted = self._trips["service_date"].between(pd.Timestamp(start), pd.Timestamp(end))
        return self._trips[wanted].reset_index(drop=True)

    def station_days(self) -> pd.DataFrame:
        return station_days(self._trips, _days_between(self._first_day, self.last_full_day))

    def complete_weeks(self, n: int) -> list[date]:
        if n < 1:
            raise ValueError(f"n must be at least 1, got {n}")
        sunday = self.last_full_day - timedelta(days=(self.last_full_day.weekday() + 1) % 7)
        monday = sunday - timedelta(days=7 * n - 1)
        if monday < self._first_day:
            raise ValueError(f"fewer than {n} complete weeks between {self._first_day} "
                             f"and {self.last_full_day}")
        return _days_between(monday, sunday)


def assert_same_table(got: pd.DataFrame, want: pd.DataFrame) -> None:
    """Exactly equal: rows, order, index, types, categories and their order, and bytes."""
    pd.testing.assert_frame_equal(got, want, check_exact=True, check_index_type=True,
                                  check_column_type=True, check_categorical=True,
                                  check_flags=True)
    assert type(got.index) is type(want.index) and got.index.equals(want.index)
    assert list(got.columns) == list(want.columns)
    assert list(got.dtypes) == list(want.dtypes)
    assert got.attrs == want.attrs == {}
    for column in want:
        if isinstance(want[column].dtype, pd.CategoricalDtype):
            assert got[column].cat.categories.equals(want[column].cat.categories)
            assert got[column].cat.categories.dtype == want[column].cat.categories.dtype
            assert got[column].cat.ordered == want[column].cat.ordered
        values = [table[column].to_numpy() for table in (got, want)]
        if values[1].dtype.kind in "biufmM":   # bit for bit, so -0.0 and NaN show too
            assert values[0].tobytes() == values[1].tobytes(), column
