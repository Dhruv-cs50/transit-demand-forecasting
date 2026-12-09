# S12-05c report: keep `History`'s months in a compact form

**Status: DONE_WITH_CONCERNS.** Commits `6e111bc` (the story) and `1ede74e` (one memory fix found
while measuring). Results are identical to today's on every check; `baseline_sections` at
58 months wasn't measured (level 2). Concerns are at the end.

## Old results, saved before any code changed

Script: `/private/tmp/claude-501/s/197052815045/scratchpad/task5c/parity.py` (throwaway, outside
the repo). Run at `f63fdcc` from the repo root with `-W error`:

```
1436 results: {'ok': 1082, 'error': 354}
empty tables: 246
saved /private/tmp/claude-501/s/197052815045/scratchpad/task5c/old_results.pkl
```

A second run of the old code against the saved file: `compared 1436; different: 0`.

What it covers (all made up): 8 roots, both date meanings, each with
- `plain`: Aug 2025 - Mar 2026 (+ April 1 to close March), all 50 stations to December, then six;
  November has riders up to 10^15 with every 7th row 2^53+1; December has about 46,000
  different rider values (so its codes need int32).
- `later_as_earlier`: December's file copied over October's (later rows filed early).
- `earlier_twice`: September's file copied over October's (the same days in two files).
- `mixed_types`: September rewritten with float riders and int32 hours.

For 9 cutoffs (Aug 1 and 2, Sep 30, Oct 1, Nov 15, Dec 31, Jan 1, Feb 28, Mar 31): `cutoff`,
`last_full_day`, `first_day`, `repr`, `station_days()`, `trips()` for 17-ish ranges (everything,
empty because start > end, before the first day, one-day ranges incl. the open day, the first
day and month edges, ranges across months, and the leak errors), `complete_weeks(n)` for n in
1, 2, 5, 40, 0 (with errors), and on the plain roots from January on: `shares` (3 settings x 2
`history_start`s), `baseline_stations` and `baseline_sections` (n = 1, 4). Errors are kept as
(type, text). The comparison is `assert_frame_equal(check_exact=True)` plus exact dtypes, index
type, attrs, category lists and their dtypes, and the raw bytes of every numeric/date column.

## What I built (`crowding/source.py`)

`History` no longer holds `_trips`. It holds:
- `_months`: one packed table per month, in month order. `_pack` turns every non-station column
  into a pandas category built from the rows that are left after the read filters and
  `_with_trip_types`. Station columns keep the fixed `STATION_DTYPE`. Packed months are never
  joined.
- `_empty`: a zero-row table, the join of each month's zero-row copy. Its types are the types
  today's joined table had (pandas 3 counts empty tables when it picks a joined type; checked).
- `_daily`: each month's riders by service date and origin, joined. `station_days()` passes it to
  the unchanged `station_days` function.

`until`: the checks, filters and errors are unchanged. The loop reads, types, packs and sums one
month, then `del`s it before the next read. Each month's zero-row template is built from the
packed month (`_unpack` with no rows), so neither the read rows nor a file's own category lists
are kept. After each month, `until` releases Arrow's unused pool memory (`1ede74e`, see
Measurements). If a month's riders type differs from the joined type
(never for `normalise` output), its daily totals are summed again in the joined type, as today's
join would have done. That path unpacks one whole month (every column) and then converts its
riders column to the joined type.

`trips(start, end)`: the leak check is unchanged. For each month it checks the service-date
categories (not the file name), unpacks only matching rows with `_unpack`, and always returns
`pd.concat([_empty, *parts], ignore_index=True)`. That keeps today's types, order and
`RangeIndex`, gives an empty table with the same types when nothing matches, and always returns
a new table.

Docs line: the description at the top now says "For tables from `normalise`, it gives the same
results ...".

`_trips` appeared only in `crowding/source.py` (lines 523, 568, 569, 573 before the change). No
other code or test used it.

## Tests

New in `tests/test_crowding_source.py`:
- `test_history_matches_the_old_one` (8 cases: 2 date meanings x 4 roots: plain,
  later rows filed as an earlier month, the same days in two files, and mixed types with
  float riders in August and int32 hours, so September's riders above 2^53 are summed as floats
  today) at 7 cutoffs, including one before the data (error), the first day (all empty) and a
  1st of the month (empty month). Each month has different rider values; October has more
  than 32,767. Compares attributes and `repr`, `station_days()`, `trips()` for about 14 ranges
  (empty, one-day, open day, across months, before the data, the leak errors) and
  `complete_weeks` (with errors).
- `test_history_matches_the_old_one_for_months_from_normalise` (the existing `root` fixture).
- `test_packed_history_has_no_later_values`: rows from the open day on have riders from
  7,654,321; November's file is copied over September's. Checks rows, that every category list
  holds only values in its column, and `_daily`. It then walks every object `History` can reach
  (except classes, modules and functions) and finds no later date, no later rider value, no
  later date stored as a plain number (us or ns), and no path.
- `test_category_lists_saved_in_a_file_are_not_kept`: an hours column saved as a string category
  whose list includes "later only", a value only on later rows. No category list `History` can
  reach holds it.
- `test_files_changed_after_until_change_nothing`: changes every file and `meta.json`, then
  deletes the root and makes `pd.read_parquet` fail; every result is unchanged.
- `test_changing_any_returned_table_changes_nothing`: a whole month, one day, an empty result
  and `station_days()`; adds a column and changes a station, a date and riders in place.
- `test_trips_unpacks_only_matching_months`: records what `_unpack` returns; August's rows in
  two files are unpacked twice; a misfiled month's name doesn't count.
- `test_each_month_is_freed_before_the_next_is_read`: weak references to each typed month and
  traced NumPy memory at each read (garbage collection off).

`tests/crowding_old_history.py` (new): a copy of today's `History` (`OldHistory`) and
`assert_same_table`, used only for comparisons. `assert_same_table` checks rows, order, index
type, column order, dtypes, attrs, category lists and their order and dtype, and the raw bytes of
numeric and date columns.

New in `tests/test_crowding_sections.py`: `test_forecasts_and_baselines_match_the_old_history`
only: `shares` (3 settings), a SARIMA station forecast and its warnings (the cheapest spec, fit
from 2026-07-01 to keep it about 3.7 s), the section forecast and its counts, and both baselines
(n = 4 and 8), exact.

No existing test was edited.

### RED (new tests on the old code, before `source.py` changed)

`~/.venvs/tdf-py314/bin/python -m pytest -W error -p no:cacheprovider -q tests/test_crowding_source.py -k "old_one or packed_history or files_changed_after or changing_any or unpacks_only or freed_before_the_next_is_read"`
```
E       AttributeError: module 'crowding.source' has no attribute '_unpack'
E       AttributeError: module 'crowding.source' has no attribute '_unpack'
E       AttributeError: 'History' object has no attribute '_months'
E       assert [[], [True], ..., True, True]] == [[], [False],...False, False]]
E         
E         At index 1 diff: [True] != [False]
E         Use -v to get more diff
FAILED tests/test_crowding_source.py::test_trips_unpacks_only_matching_months[calendar]
FAILED tests/test_crowding_source.py::test_trips_unpacks_only_matching_months[service]
FAILED tests/test_crowding_source.py::test_packed_history_has_no_later_values
FAILED tests/test_crowding_source.py::test_each_month_is_freed_before_the_next_is_read
4 failed, 11 passed, 247 deselected in 3.74s
```
Why this was expected: the real behaviour failure is the freed-month test. Today's list
comprehension keeps every typed month alive while the next is read (`[True]` at the second
read). The other two fail because the internals they inspect don't exist yet, which is not a
behaviour failure. The comparison and copy tests pass on the old code, as they must (there's
nothing to compare yet). The deliberate mistakes below show they can fail.

### RED, second cycle: a file's own category list (before templates came from packed months)

At this point each template was `trips.iloc[:0].copy()`.
`~/.venvs/tdf-py314/bin/python -m pytest -W error -p no:cacheprovider -q tests/test_crowding_source.py -k category_lists_saved`
```
E       AssertionError: assert ([CategoricalDtype(categories=['12', '16', '19', '24', 'AN', 'AS', 'BE', 'BF', 'BK', 'BP',\n                  'CC', 'CL'...', '2026-10-12',\n                  '2026-10-13', '2026-10-14'],\n, ordered=False, categories_dtype=datetime64[us]), ...] and not [CategoricalDtype(categories=['10', '11', '12', '13', '14', '15', '16', '17', '18', '19',\n                  '20', '21'...'25', '26', '3', '4', '5', '6',\n                  '7', '8', '9', 'later only'],\n, ordered=False, categories_dtype=str)])
1 failed, 262 deselected in 1.17s
```
Expected: the zero-row template copied the read hours column's dtype, and with it the file's
whole category list, including "later only". (A first version of this test used a categorical
riders column and passed on that code. Parquet stores integer categories as plain int64, so
there was nothing to keep; only string categories survive a round trip.)

GREEN after building templates from the packed month:
`... -q tests/test_crowding_source.py tests/test_crowding_sections.py -k "category_lists_saved or old or packed or freed or unpacks or changing_any or files_changed"`
```
21 passed, 344 deselected in 13.84s
```

### GREEN

Before the category test existed (`432 passed`), and on the final commit `1ede74e`:
`~/.venvs/tdf-py314/bin/python -m pytest -W error -p no:cacheprovider -q tests/test_crowding_source.py tests/test_crowding_sections.py tests/test_crowding_stations.py`
```
.                                                                        [100%]
433 passed in 62.99s (0:01:02)
```

### Parity with the saved old results

Same script, new code (`parity.py compare old_results.pkl`, output in `parity_new.txt`):
```
1436 results: {'ok': 1082, 'error': 354}
empty tables: 246
compared 1436; different: 0
```

## Known differences (files that `normalise` and the writers can't produce)

1. **Float riders, with one service day's rows split over two month files.** Today's code sums
   that station-day in one pass over all its rows. The new code sums each month, then adds the
   month totals, so the last bits can differ. Reproducer
   (`/private/tmp/claude-501/s/197052815045/scratchpad/task5c/float_gap.py`, output in
   `float_gap.txt`):
   ```
   one_file_each: station-days that differ: 0 of 3050; largest difference 0
   august_twice: station-days that differ: 0 of 3050; largest difference 0
   august_split_over_two_files: station-days that differ: 12 of 3050; largest difference 1.46e-11
   ```
   Integer riders are always exact (integer sums don't depend on grouping), and `normalise`
   always gives int64. A day is only in two files if someone copies or edits files by hand,
   because each written month file holds only its own service month. Fixing this would mean
   changing the design's `_daily`, which the brief says not to do.
2. **A stored hours or riders column that is categorical.** Parquet keeps a category list only
   for string values (integer categories come back as plain int64; checked). A string category
   list can hold values from rows the filter removes, so today's `History` can hold them (a
   leak). The new code builds every category list and every zero-row template from the rows
   that are left (`test_category_lists_saved_in_a_file_are_not_kept`, RED then GREEN, below).
   So `trips()` returns such a column as plain values of the category's type, not as a
   category. I chose the leak rule over sameness here. Also, riders of a type that can't be
   summed (for example a category) now make `until` raise the sum error, because the daily
   totals are built while loading. Today `until` works and `station_days()` raises. `normalise`
   and the writers never produce either case from real files.
3. **`-0.0` riders** become `0.0`, because categories treat them as one value. Equal under `==`.

**The controller has accepted two of these differences** (fix round 1), because `normalise`
output can't trigger them: `-0.0` riders coming back as `0.0`, and errors from adding up daily
riders being raised by `until` (so with several bad months, a different error can come first).
The class docstring now says so.

## Measurements: method

Scripts (throwaway, in `/private/tmp/claude-501/s/197052815045/scratchpad/task5c/`):
- `watch.py` runs one process and samples it about every 4 ms with
  `proc_pid_rusage(pid, RUSAGE_INFO_V4)`, field `ri_phys_footprint` (footprint, not RSS). It
  checks the pressure level (`kern.memorystatus_vm_pressure_level`) and swap (`vm.swapusage`)
  every 50 ms. It stops its own child with SIGKILL, by exact process ID, at the run's limit,
  at level 4, if the level rises from 1 to 2, if swap grows by more than 1 GB, or after 600 s.
  It refuses to start at level 4 or within 120 s of any stop (`last_stop.txt`), so a loop can't
  skip the wait.
- "Peak" is the process's own `ri_lifetime_max_phys_footprint`, printed by the process just before
  it exits, so it includes spikes between samples. Check: a 150 MB allocation reported
  167,297,552 bytes; `/usr/bin/time -l` reported a peak footprint of 167,330,320 bytes.
- Watcher checks: a 100 MB limit stopped a 150 MB run at 105 MB, and an immediate restart was
  refused (`REFUSED restart_check: only 0 s since the last stop`).
- `gen.py` writes made-up calendar-dated months with `combine_and_write`, one month per table
  (about 830,000 rows). Every (origin, hour, destination) cell can appear; station sizes are
  log-normal, hours have commute peaks, weekends are quieter. Data starts 2022-01-01, which is
  `history_start`, so `shares` reads every row.
- `bench.py` runs one step per process: `until` only, or `until` then `station_days()`,
  `shares(26, 1)` (two calls) or `baseline_sections(next month, 8)` with
  `tests/fixtures/crowding/gtfs_small_network.json` (it covers all 50 stations).
- `run_size.sh` runs the four steps of one size, one at a time, and stops at the first stopped
  or failed run.
- MB means 1,000,000 bytes. Swap is for the whole Mac.

## Self-review

- **Leaks.** Rows are filtered by `read_parquet(filters=...)` before `_with_trip_types` and
  before any category list is built. Every packed category list, every zero-row template and the
  daily totals come from those rows only. `_with_trip_types` clears `attrs`, so parquet metadata
  isn't kept; parquet statistics never reach pandas. `History` keeps no path, file handle or
  reader: the reachable-object test finds no path, no later date (as a date or as a plain us/ns
  number) and no later rider value, and file changes and deletion after `until` change nothing.
  A file whose rows belong to a later month is filtered the same way (tested: later rows
  filed as an earlier month leave it empty). The leak checks in `until` (439-456 at `d5f92d9`) and
  `trips` (470-471) are unchanged.
- **Same results.** Comparison tests and the parity script check exact rows, order, index,
  dtypes, category lists and their order, and raw bytes. They cover months with different
  categories (each month's riders differ; one month has over 32,767), empty months and ranges,
  one-day ranges, the open day, rows filed in the wrong month, the same days in two files,
  mixed types across months, riders above 2^53, both date meanings and errors.
- **Memory.** No step joins packed months. In `until`, only one month is unpacked at a time:
  `trips` is deleted before the next read, the template is built from the packed month, and
  the rare re-sum path unpacks one whole month (every column) and converts its riders column. The
  `enumerate` in that path walks zero-row templates, which hold nothing. Nothing is cached
  apart from the daily totals.
- **Tests.** Deliberate mistakes are below. The new tests run with `-W error` and no new
  warnings. `source.py` is 650 lines at `1ede74e` (653 after the fix-round docstring); it is
  getting long, but I didn't split it.

## Deliberate mistakes (scratch copy; `mutate.py`, output in `mutants.txt`)

Each mistake was applied alone to a copy of `6e111bc`'s `source.py` (`1ede74e` only adds the
pool release), then `test_crowding_source.py` and the
new sections comparison test ran with `-W error`. Every line, with the tests that failed:
```
OK  control: not caught | 264 passed in 17.56s
OK  categories built before filtering: caught | 2 failed, 262 passed in 16.62s
      FAILED source.py::test_packed_history_has_no_later_values
      FAILED source.py::test_category_lists_saved_in_a_file_are_not_kept
OK  riders unpacked as float: caught | 11 failed, 253 passed in 14.86s
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
OK  hours unpacked as int32: caught | 12 failed, 252 passed in 18.39s
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
      FAILED source.py::test_category_lists_saved_in_a_file_are_not_kept
OK  no zero-row table when months match: caught | 2 failed, 262 passed in 16.44s
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
OK  empty result is _empty itself: caught | 1 failed, 263 passed in 16.74s
      FAILED source.py::test_changing_any_returned_table_changes_nothing
OK  months joined in reverse order: caught | 11 failed, 253 passed in 17.33s
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
OK  rows sorted within a month: caught | 11 failed, 253 passed in 15.00s
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
OK  end day left out: caught | 16 failed, 248 passed in 15.60s
      FAILED source.py::test_december_31_after_midnight_comes_from_the_next_years_file
      FAILED source.py::test_combine_and_write_completes_december_31_from_the_next_table
      FAILED source.py::test_service_dated_history_has_no_open_day
      FAILED source.py::test_yearly_files_written_without_combine_are_rejected
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
      FAILED sections.py::test_forecasts_and_baselines_match_the_old_history
OK  a month is chosen by its first day only: caught | 16 failed, 248 passed in 10.47s
      FAILED source.py::test_december_31_after_midnight_comes_from_the_next_years_file
      FAILED source.py::test_combine_and_write_completes_december_31_from_the_next_table
      FAILED source.py::test_open_day_request_is_allowed_but_returns_nothing_for_it
      FAILED source.py::test_yearly_files_written_without_combine_are_rejected
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
      FAILED sections.py::test_forecasts_and_baselines_match_the_old_history
OK  station categories trimmed: caught | 12 failed, 252 passed in 9.92s
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
      FAILED sections.py::test_forecasts_and_baselines_match_the_old_history
OK  loop variable kept (no del): caught | 1 failed, 263 passed in 15.27s
      FAILED source.py::test_each_month_is_freed_before_the_next_is_read
OK  riders unpacked as int32: caught | 11 failed, 253 passed in 14.74s
      FAILED source.py::test_history_matches_the_old_one[calendar-plain]
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[calendar]
      FAILED source.py::test_history_matches_the_old_one[service-plain]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
      FAILED source.py::test_trips_unpacks_only_matching_months[service]
      FAILED source.py::test_history_matches_the_old_one_for_months_from_normalise
OK  zero-row table taken from the read rows (a view): caught | 2 failed, 262 passed in 16.82s
      FAILED source.py::test_category_lists_saved_in_a_file_are_not_kept
      FAILED source.py::test_each_month_is_freed_before_the_next_is_read
OK  zero-row table copied from the read rows: caught | 1 failed, 263 passed in 17.23s
      FAILED source.py::test_category_lists_saved_in_a_file_are_not_kept
OK  daily totals not summed in the joined type: caught | 2 failed, 262 passed in 24.47s
      FAILED source.py::test_history_matches_the_old_one[calendar-mixed_types]
      FAILED source.py::test_history_matches_the_old_one[service-mixed_types]
OK  daily totals dedupe misfiled days: caught | 4 failed, 260 passed in 19.34s
      FAILED source.py::test_history_matches_the_old_one[calendar-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[calendar-earlier_twice]
      FAILED source.py::test_history_matches_the_old_one[service-later_as_earlier]
      FAILED source.py::test_history_matches_the_old_one[service-earlier_twice]
OK  keeps the root path: caught | 1 failed, 263 passed in 22.04s
      FAILED source.py::test_packed_history_has_no_later_values
restored the good source: True
```
- Notes: in an earlier run, "hours unpacked as int32" wasn't caught, because the template then came
  from the read rows (int64) and the join restored int64 with the same values. With templates
  built from the packed months, it is caught. An earlier version of the "categories built before
  filtering" mistake failed for the wrong reason (it wrote into a read-only array); the fixed one
  is caught by exactly the two leak tests. With the category-list check removed, the
  reachable-object scan alone still caught it (it found December 1).

## Measurements: results

Disk before: 134-137 GB free. Temporary data peaked at about 100 MB (the 58-month root), plus
about 90 MB in the stopped run's temporary folder.

### Test data (writing; not one of this story's measurements)

| Run | Months | Rows | Start | Peak | Time | Level before/after | Swap before/after (MB) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `gen58` | 58 | (stopped) | 71 MB | 692 MB (sampled) | stopped at 23.0 s | 1 / 2 | 7,850 / 7,523 |
| `gen58_second_try` (after the 2-min wait) | 58 | 48,125,582 | 71 MB | 671 MB | 55.1 s | 2 / 2 | 7,218 / 7,438 |

The first run started at level 1 and the watcher stopped it when the level rose to 2. SIGKILL
left its private temporary folder (`crowding-ix3wvfc0`, about 89 MB). I checked it was mine
(the expected month folders) and deleted it with Python by full path; afterwards no
`crowding-*` folder was left. The watcher refused anything for 120 s; the second try started at
level 2 under the level 2 rules. 58 months were written, 2022-01 to 2026-10 (October's last day open).

### First 12-month run, before the second commit (code `6e111bc`)

| Step (own process) | Rows | Start | Peak | Step time | Level | Swap (MB) |
| --- | --- | --- | --- | --- | --- | --- |
| `until` | 9,926,708 | 143 MB | 522 MB | 1.35 s | 2 / 2 | 7,421 / 7,405 |
| + `station_days()` | same | 143 MB | 534 MB | 0.01 s | 2 / 2 | 7,405 / 7,396 |
| + `shares(26, 1)` x2 | same | 143 MB | 653 MB | 0.43, 0.37 s | 2 / 2 | 7,396 / 7,396 |
| + `baseline_sections(8)` | same | 143 MB | 923 MB | 0.78 s | 2 / 2 | 7,396 / 7,379 |

Packed rows took 69.8 MB (7.03 bytes a row), but `until` left 499 MB of footprint. A profile of
one 12-month `until` (`diag.py`, `diag12*.txt`) showed the footprint growing about 22 MB a month
while Arrow's pool reported 0 bytes in use between reads; `release_unused()` at the end gave
back 107 MB. Releasing it before each read gave 295 MB before the 11th read instead of 436 MB.
(Correction, fix round 1: the growth in `diag12.txt` slowed from read to read and then dropped
at the 12th read, so it doesn't show that growth would keep going. My earlier line projection
of about 1.5 GB at 58 months went further than the data.) I made **one code change in a new
commit, `1ede74e`**: release Arrow's unused memory after each month in `until`. What was
measured: at 12 months the `until` peak fell from 522 to 480 MB, and the footprint after
`until` fell from 499 to 389-398 MB. No test checks this release. Results don't change: the
crowding tests and the parity check pass.

### Measurement 3 (code `1ede74e`; every run started and ended at level 2)

| Size | Step (own process) | Rows | Start | **Peak** | Step time | Swap before/after (MB) |
| --- | --- | --- | --- | --- | --- | --- |
| 12 months | `until` | 9,926,708 | 143 MB | **480 MB** | 1.38 s | 7,220 / 7,220 |
| 12 | + `station_days()` | same | 144 MB | **491 MB** | 0.01 s | 7,220 / 7,212 |
| 12 | + `shares(26, 1)` x2 | same | 143 MB | **563 MB** | 0.39, 0.36 s | 7,212 / 7,212 |
| 12 | + `baseline_sections(8)` | same | 143 MB | **868 MB** | 0.74 s | 7,212 / 7,203 |
| 29 months | `until` | 24,023,422 | 143 MB | **632 MB** | 3.01 s | 7,203 / 7,203 |
| 29 | + `station_days()` | same | 143 MB | **628 MB** | 0.01 s | 7,203 / 7,153 |
| 29 | + `shares(26, 1)` x2 | same | 143 MB | **694 MB** | 0.94, 0.88 s | 7,153 / 7,128 |
| 29 | + `baseline_sections(8)` | same | 143 MB | **1,000 MB** | 0.75 s | 7,119 / 7,217 |
| 58 months | `until` | **48,101,705** | 143 MB | **869 MB** | 6.06 s | 7,217 / 7,217 |
| 58 | + `station_days()` | same | 143 MB | **830 MB** | 0.02 s | 7,217 / 7,245 |
| 58 | + `shares(26, 1)` x2 | same | 143 MB | **964 MB** | 1.82, 1.72 s | 7,245 / 7,237 |
| 58 | + `baseline_sections(8)` | | | **not run** | | |

- "Start" is the footprint after imports (pandas, pyarrow, statsmodels, the network). Peaks are
  for the whole process, so each step's peak includes `until`.
- At 58 months the packed months take 338.3 MB (7.03 bytes a row) and the daily totals 1.5 MB.
  Today's single table would be about 1.6 GB (estimated, not measured: 48.1M rows x 34 bytes a
  row, the size Task 5 measured).
- **At 48M rows:** `until` **869 MB, measured**; `station_days()` **830 MB, measured**;
  `shares` **964 MB, measured**; `baseline_sections(8)` **about 1.23 GB, estimated**. The
  estimate is a straight line through 868 MB (9.9M rows) and 1,000 MB (24.0M rows), which gives
  1,226 MB. A second check agrees: the baseline added 470 and 465 MB on top of the footprint
  after `until` at 12 and 29 months, and that footprint was 763-769 MB at 58 months. All are
  under the design's limits (1.0 GB for `until`, 1.8 GB for the rest) and its 2.5 GB target.
- **Not measured: `baseline_sections` at 58 months.** At level 2 I only ran steps expected to
  stay under about 1 GB, and it was expected at about 1.23 GB. The 29-month run (1,000 MB) was
  at that bound. Before running it, I estimated it at about 1.01-1.02 GB (the 29-month `until`
  footprint plus the 470 MB the baseline added at 12 months). That is just over "about 1 GB", so
  this was a judgement call. I ran it once, with the watcher set to stop at 1.1 GB.
- **Swap over the session:** each run's swap growth was well under 1 GB (largest +220 MB, while
  writing). But Mac-wide swap went from about 5.7 GB in use (7.2 GB total) at my first check to
  6.8-7.9 GB in use (8.2 GB total) during the data and measurement runs. The level stayed at 2
  (once 1). I can't tell how much of that was mine; the Mac was in use.
- The watcher's longest gap between samples in these runs was 7.0 ms. Sampled peaks matched the
  reported lifetime peaks to within 1 MB.
- Rows `shares` reads: all of them (the data starts on `history_start`, 2022-01-01).

### Measurement 4: time (58 months, 48.1M rows)

- Full `until`: **6.06 s** (6.11 s and 6.03 s in the other two 58-month processes). The design
  expected about 3 s. The extra time is reading plus building categories for four columns a month.
- One `shares(26, 1)` call: **1.82 s** (second call 1.72 s), under the 8 s limit, so
  `sections.py` is unchanged.
- 27 calls: 27 x 1.72-1.82 s = **46-49 s**, plus one `until` (6 s) = about 52-55 s.
- 72 calls: 72 x 1.72-1.82 s = **124-131 s** (about 2.1-2.2 minutes), plus `until`, about
  2.2-2.3 minutes. Task 5 estimated about 12 minutes for 72 calls with the old table.

### Stopped runs

Only `gen58` (above) and my deliberate watcher check (`stop_check`, a 150 MB allocation with a
100 MB limit, stopped at 105 MB). Each stop was followed by the 120 s wait, which the watcher
enforces itself (it refused `restart_check` straight after `stop_check`).

## Commits

- `6e111bc` feat(crowding): keep History's months in a compact form
- `1ede74e` perf(crowding): give Arrow's freed read buffers back after each month

Per the coordinator's later instruction, neither commit has a Co-Authored-By line.

Full suite before any change: `1201 passed, 2 skipped, 38 warnings, 80 subtests passed in 128.78s`.
Full suite before the first commit:
```
1218 passed, 2 skipped, 38 warnings, 80 subtests passed in 146.79s (0:02:26)
```
(17 new test cases; same 38 warnings, at the same places.)
Full suite again on the final commit `1ede74e` (`full_final.txt`):
```
1218 passed, 2 skipped, 38 warnings, 80 subtests passed in 136.45s (0:02:16)
``` After the second commit, the
three crowding files: `433 passed in 62.99s` (`-W error`), and the parity check again gave
`compared 1436; different: 0` (`parity_final.txt`).

## Concerns

1. `baseline_sections` at 48M rows is estimated (about 1.23 GB), not measured, because of level 2.
2. `until` takes about 6 s at 48M rows, twice the design's estimate. That is still small next to
   the `shares` savings.
3. The second commit (`1ede74e`) wasn't in the design. It calls
   `pa.default_memory_pool().release_unused()` once a month, which affects only how much freed
   memory Arrow keeps. Measured at 12 months: peak 522 -> 480 MB, footprint after `until`
   499 -> 389-398 MB. No test checks it, and the data doesn't show how the saving changes with size.
4. The known differences above, all for files `normalise` and the writers can't produce.
5. `source.py` is 650 lines at `1ede74e` (653 after fix round 1). I didn't split it.
6. Checked: `release_unused()` needs a recent pyarrow. CI's crowding tests use
   `requirements-lock.txt` (pyarrow 26.0.0, pandas 3.0.6). `Dockerfile.api` pins pyarrow 16.0.0
   and pandas 2.2.0, but that image doesn't copy `crowding/`, and its CI job runs only the API
   tests. The `_empty` join also relies on pandas 3 counting empty tables when it picks a
   joined type (checked on 3.0.6); under pandas 2 that rule was different.

## Temporary files

All in `/private/tmp/claude-501/s/197052815045/scratchpad/task5c/`:
- Scripts: `parity.py`, `mutate.py`, `watch.py`, `mem.py`, `gen.py`, `bench.py`, `run_size.sh`,
  `diag.py`, `alloc_check.py`, `float_gap.py`.
- Output: `old_results.pkl` (old results, about the size of the tables), `parity_new.txt`,
  `parity_final.txt`, `red.txt`, `green.txt`, `full_before.txt`, `full_after.txt`, `mutants.txt`,
  `float_gap.txt`, `gen58.txt`, `gen58b.txt`, `m3_12.txt`, `m3_12b.txt`, `m3_29.txt`,
  `m3_29_baseline.txt`, `m3_58.txt`, `diag12*.txt`, `last_stop.txt`.
- Copies: `old/` (old `source.py` and test files), `new_source.py`, `copy/` (small scratch copy
  of the code; its `source.py` is restored to the good version).
- **Deleted, with Python by full path, and checked gone:** `data/root58` (101.1 MB), `data/`,
  two small scratch roots (`tmp_2wdvsqr`, `tmpcl7p9m1z`), `copy2/`, every `parity_roots/`, and the
  stopped run's `crowding-ix3wvfc0` in the system temporary folder. I once ran `rm -rf` on a
  shell-variable path (`$S/copy2`) before it existed; it deleted nothing, and I didn't do it again.

## Fix round 1

Docs only; no logic changed. Commit `99ced45`
`docs(crowding): say which tables History matches the old results for` (only
`crowding/source.py`, 6 lines added, 3 removed, no Co-Authored-By line).

1. **Class docstring:** the same-results promise is now limited to tables from `normalise`, as in
   the module description. It adds: "Others can differ: `-0.0` riders come back as `0.0`, and
   errors from adding up daily riders are raised by `until`."
2. **`1ede74e` comment:** now says only what was measured. On 12 made-up months, releasing
   Arrow's buffers lowered the peak footprint from 522 to 480 MB, and the footprint after
   `until` from 499 to 389-398 MB. It also says no test checks this. The report's measurement
   section and concern 3 are corrected the same way. The "kept growing" and "about 1.5 GB at
   58 months" claims are withdrawn, with a note saying why.
3. **Report:** the re-sum path unpacks every column of one month, then converts riders (corrected
   in "What I built" and the self-review). `source.py` is 650 lines at `1ede74e` (653 now).
   "Today's single table would be about 1.6 GB" is labelled as an estimate. The known
   differences now say the controller accepted the two.

Command: `~/.venvs/tdf-py314/bin/python -m pytest -W error -p no:cacheprovider -q tests/test_crowding_source.py`
(with `PYTHONDONTWRITEBYTECODE=1`; output in `fix1.txt`)
```
...............................................                          [100%]
263 passed in 14.02s
```
I didn't run the full suite or any measurements.
