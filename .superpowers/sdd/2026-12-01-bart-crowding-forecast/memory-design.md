# Memory design for S12-05b and S12-05c (architect a6b92cba9a0b9553e; approved by the controller)

Goal: every step stays under about 2.5 GB at about 48M rows on this 8 GB Mac. Results, hashes, stored
rows, errors, leak rules and crash safety must not change. Line numbers are for `d5f92d9`.

## S12-05b: writing (`crowding/source.py`, `tests/test_crowding_source.py`)

```python
def combine_and_write(frames: Iterable[pd.DataFrame], root: Path, *,
                      date_meaning: DateMeaning) -> dict[str, MonthInfo]
```

Takes `normalise` output, one yearly table at a time. The promise below covers only `normalise`
output: integer riders, and service hours 3-26 with none missing (clarified after review; R46).
It must match
`write_months(combine(list(frames)), root, date_meaning=date_meaning)` exactly. `combine` and
`write_months` stay and keep working. Don't use `combine` for the full data; it still needs 8-9 GB.

1. Check `date_meaning` and any existing `meta.json`.
2. For each table: run `_with_trip_types`; add its source dates to `present`; save its rows as
   `<month>/<n>.parquet` (by service month) in a private `TemporaryDirectory`; then delete EVERY
   reference to the table. Don't use `enumerate` or `zip`: in an architect's test, `enumerate` kept the
   previous item alive even after `del`. A plain loop with `del` freed it.
3. No tables: raise `ValueError`. (This differs from `combine([])`'s error message, and that's fine.)
4. Count duplicates in EVERY month, including months that won't be written. If there are any, raise
   today's error with the total. NOTHING in `root` changes before this passes.
5. Run the shared writer, deleting each month's temporary files once that month is written.

Shared writer: move `write_months`' `meta.json` steps and month loop (362-396) into one private helper
that gets months from a callback. Both functions use it. Check types before it creates `meta.json`.

Rules to keep:
- Duplicates: the key includes `service_date` (226-237), so duplicates always share a service month,
  even across files.
- December 31: its 12-3 AM rows go to December. Dates from ALL files decide which months are complete,
  and whether the last day is (373-385).
- Date gaps: the network-wide check stays in `normalise` (214-223).
- Hashes: same sort and hash code (339-346, 383-386).
- Crashes: atomic writes (301-309); create `meta.json` first (367-370); mark a month incomplete before
  replacing its file, and complete only afterwards (387-394). An input error leaves `root` unchanged.
- Errors never contain raw values (58-64). Remove temporary files after success and after any error.

Tests (also run the existing crash tests on both functions):
- `test_combine_and_write_matches_combine_then_write_months`: same rows, types, `MonthInfo` and
  `meta.json` for both date meanings, with shuffled files, December 31 and partial months
- `test_combine_and_write_finds_duplicates_before_changing_root`: same total as `combine`, including
  triples and a month that isn't written
- `test_combine_and_write_allows_shared_dates_without_duplicates`
- `test_bad_later_file_leaves_root_unchanged`: includes station errors; no raw values, and temporary
  files removed
- `test_each_table_is_freed_before_the_next_is_requested`: weak reference and traced NumPy memory

Measurements 1 and 2 (see "Measuring").

## S12-05c: `History` (`crowding/source.py`, `tests/test_crowding_source.py`, and the comparison test
in `tests/test_crowding_sections.py`)

Replace `_trips` with:
- `_months: tuple[pd.DataFrame, ...]`: after today's load filters and `_with_trip_types`, convert each
  column to a pandas category. Unpack non-station columns using `categories.dtype`. Build categories
  AFTER filtering, so they can't contain later values. Never join packed months.
- `_daily: pd.DataFrame`: each month's riders by service date and origin. `station_days()` passes it to
  the unchanged `station_days` function.

`trips()` checks each month's service-date categories, not its file name. It unpacks only matching rows
and joins them in stored order. If nothing matches, it returns an empty table with the same types.
Public signatures and stored files don't change. Keep the load filters and the rule that `History` keeps
no path (421-460), and keep 438-456 and 470-471. Changes to files after `until` must have no effect.

Tests (keep a copy of the old `History` in the tests to compare against):
- `test_history_matches_the_old_one`: exact rows, order, types and `station_days`, including empty
  ranges, misfiled months, both date meanings and large rider counts
- `test_forecasts_and_baselines_match_the_old_history`: exact `shares`, station forecasts, section
  forecasts and both baselines
- `test_packed_history_has_no_later_values`: checks rows and categories
- `test_files_changed_after_until_change_nothing`: replace, then delete, the files and `meta.json`
- `test_trips_unpacks_only_matching_months`

Measurements 3 and 4. If `shares` takes over 8 s at full size, stop and report. Don't change `sections.py`.

## Measuring
- Compare output hashes before and after, starting from `d5f92d9`, including the final month files. If
  only the file hashes differ, compare their rows and schema.
- Before each run, check `sysctl -n kern.memorystatus_vm_pressure_level`. Run one new process at a time,
  watched by a copy of Task 5's `watch.py` that stops it at 2.5 GB footprint. Record footprint, not just
  RSS. It samples every 4 ms, so it could miss a brief spike.
  - Level 1 at the start: also stop the run if the level rises to 2.
  - Level 2 at the start: only run steps that should stay under about 1 GB, and stop if the level
    reaches 4 or swap in use grows by more than 1 GB.
  - Level 4: don't run anything.
  - If that leaves a step unmeasured, say so. Don't wait longer than about 10 minutes.
1. Writing: pass one made-up month at a time (about 830,000 rows) for 12, 29, then 58 months (48M rows).
   Peak memory should stay flat. This also builds the `History` test data.
2. Real path: write made-up yearly `.csv.gz` files to disk in small parts. Run `normalise` and
   `combine_and_write` on 1, 2, 3, then 5 files. Stop if the trend points above 2.5 GB.
3. `History` at 12, 29 and 58 months: `until`, then `station_days`, `shares(26, 1)` and
   `baseline_sections(8)`, each in its own process. Limits: 1.0 GB for `until` and 1.8 GB for the rest.
4. Time: each full `until` (expected about 3 s) and each `shares` call (expected about 4-6 s).

## Left out
Loading on demand, saved summaries, parallel loading, new settings, and changes to `combine` or the
`station_days` function.
