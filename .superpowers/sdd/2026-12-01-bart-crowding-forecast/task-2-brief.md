### Task 2: Source checks and the leak-proof history

**Files:** Create `crowding/source.py`, `tests/fixtures/crowding/hourly_unconfirmed.csv`, `tests/fixtures/crowding/README.md` (says the data is made up and its format unconfirmed). Test `tests/test_crowding_source.py`.

**Interfaces:**
- Consumes: Task 1; `bart_stations.API_TO_CODE` and `bart_stations.CODES`.
- Produces:
  - `normalise(raw: Path, cfg: dict, as_of: date) -> pd.DataFrame` reads `.csv` or `.csv.gz` and returns `calendar_date, service_date, origin, destination, service_hour, riders`. It raises `SourceError`, whose message starts with the failed check: `columns`, `unreadable`, `station`, `duplicate`, `negative`, `missing_date` or `future_date`.
  - `combine(frames: list[pd.DataFrame]) -> pd.DataFrame` joins the yearly files **before** months are written, because December 31's 12-3 AM trips are in the next year's file. Duplicate rows across files raise `SourceError("duplicate ...")`.
  - `write_months(trips: pd.DataFrame, root: Path) -> dict[str, MonthInfo]` writes `trips/YYYY-MM.parquet` by service month. A month is written once all its calendar dates are present. The parquet keeps the open day's rows, and each row has its source `calendar_date`.
  - `MonthInfo(content_sha256: str, body_sha256: str, last_day_complete: bool)`. Hashes use sorted rows as UTF-8 CSV, so they don't depend on the parquet version. `content_sha256` covers full service days only. `body_sha256` covers every day except the last.
  - `station_days(trips: pd.DataFrame, days: list[date]) -> pd.DataFrame` returns `service_date, station, riders` for all 50 codes on every given day, with missing station-days as 0.
  - `History.until(root: Path, cutoff: date) -> History` reads only rows with `calendar_date <= cutoff`, or `service_date <= cutoff` for service-dated files. It has `.cutoff`, `.last_full_day` (the day before the cutoff for calendar-dated files, otherwise the cutoff), `.station_days()` through `last_full_day`, `.trips(start: date, end: date)` and `.complete_weeks(n: int) -> list[date]` (every day in the last `n` Monday-Sunday weeks that end by `last_full_day`, oldest first). Reading past the cutoff raises `LeakError`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_station_without_rows_counts_zero_riders(trips):
    days = station_days(trips, [date(2026, 11, 2)])
    assert len(days) == 50
    assert days.set_index("station").riders["OA"] == 0

def test_history_cannot_read_past_cutoff(root):
    h = History.until(root, date(2026, 10, 31))
    assert h.station_days().service_date.max() <= date(2026, 10, 31)
    with pytest.raises(LeakError):
        h.trips(date(2026, 10, 1), date(2026, 11, 1))

@pytest.mark.parametrize("bad", ["columns", "unreadable", "station", "duplicate",
                                 "negative", "missing_date", "future_date"])
def test_bad_file_is_rejected(bad, make_raw):
    with pytest.raises(SourceError, match=f"^{bad}"):
        normalise(make_raw(bad), CFG, as_of=date(2026, 12, 1))
```

  For `unreadable`, `make_raw` cuts a `.csv.gz` file in half. Also add:
  - `test_content_hash_ignores_row_order`
  - `test_changing_one_old_month_changes_only_its_hash`
  - `test_november_file_alone_allows_a_november_30_cutoff`: the month is written, `last_day_complete` is false, and `last_full_day` is November 29
  - `test_december_hours_are_hidden_from_a_november_cutoff`, even when December's file is already there
  - `test_next_file_completes_the_last_day`: `content_sha256` changes and `body_sha256` doesn't
  - `test_december_31_after_midnight_comes_from_the_next_years_file`
  - `test_monthly_totals_are_preserved`
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_source.py`. Expected: FAIL, module not found.
- [ ] **Step 3:** Implement. Read each calendar year's file in chunks and store months by service date. Check dates across all of BART, not per station. The 12-3 AM rows on 2022-01-01 belong to 2021, so leave them out and count them.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): check hourly files and block leakage`.

