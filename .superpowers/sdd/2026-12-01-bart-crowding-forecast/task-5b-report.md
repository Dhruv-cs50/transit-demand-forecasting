# S12-05b report: write the full BART data one table at a time

**Status:** DONE_WITH_CONCERNS (full-size yearly files weren't measured; see "Concerns").
The "same results" promise covers only `normalise` output. Other tables can give different
results; see "Known differences".
**Commits** (not pushed):
- `af1f66c` feat(crowding): combine and write yearly tables one at a time. It is on top of
  `4f17969` and changes only `crowding/source.py` and `tests/test_crowding_source.py`. This is
  the commit I measured.
- `854d01f` docs(crowding): say which tables combine_and_write matches for. It changes only a
  docstring and a comment in `crowding/source.py`. See "Fix round 1" at the end.

## What I built

- **`combine_and_write(frames, root, *, date_meaning)`** follows the design's steps:
  1. Check `date_meaning` and `meta.json` before asking for the first table.
  2. For each table: fix its types, add its source dates, and save its rows as
     `<month>/<n>.parquet`. Then delete every reference to the table. It uses a plain loop
     with `del`, not `enumerate` or `zip`.
  3. If there were no tables, raise `ValueError`.
  4. Count duplicates in every saved month, including months that won't be written. If there
     are any, raise today's error with the total.
  5. Check `meta.json` again, check the dates, then write the months. Delete each month's
     temporary files once it has been written.
- **`_write_each_month`** is the shared code that creates `meta.json` and writes the months.
  It gets each month's rows from a callback. It is a generator that yields each month once
  it's written, so `combine_and_write` knows when to delete that month's temporary files.
- **Small helpers:** `_check_meta`, `_source_dates`, `_days_and_months` and `_save_by_month`.
  I split `_check_duplicates` into counting (`_count_duplicates`) and raising the error, so
  the error text is still in one place.
- `source.py` grew from 488 to 581 lines. I don't think it needs splitting yet, but S12-05c
  will add more.

Choices worth checking in review:
- **`meta.json` is read twice.** The first read fails early. The second is the one used,
  because reading tables is slow and flags may change meanwhile. Using old flags could mark
  an incomplete month complete. `test_flags_changed_while_tables_are_read_are_kept` checks it.
- **Types:** a zero-row copy of each table is joined to every month. Mixed number types then
  give the same types as `combine`, and a month can have no rows. These are copies, because
  zero-row views kept the whole table in memory (the memory test catches that).
- **Bad dates:** today, `write_months` creates `meta.json` before it fails on a missing date
  or a year Python can't represent. It still does. `combine_and_write` checks those dates
  first, so `root` doesn't change. My first draft of `write_months` failed before creating
  `meta.json` for impossible years, so I fixed that before committing.
- **The month filter is still in the shared writer**, so unusual service dates (such as
  ones with a time of day) end up in the same months as before.

## Before-and-after comparison

`snapshot.py` (throwaway) ran 138 cases through the old path, before I changed any code. I
first checked that `crowding/` and `tests/` at `4f17969` match `d5f92d9`. The cases cover:
- both date meanings, with new and existing output folders
- three yearly files, and files and rows in a shuffled order
- months split between tables, a gap, and partial months
- text station codes, other date units, mixed and fractional rider numbers, an extra column,
  and empty tables
- months with no rows, and night-only and daytime-only tables
- several kinds of duplicates, bad stations, missing columns, missing dates, and bad or
  mismatched `meta.json`

For each case I saved the results and their order, all three `MonthInfo` values, the
`meta.json` text, SHA-256 hashes of every file, parquet schema and metadata, and stored rows,
the types and row counts, the "not written" messages, the error type and text, and whether
`root` exists. I also checked that the input tables and their `attrs` didn't change.

```
pair 138 cases; 42 end in an error; 2197 files; sha256 92eac81a256b2001      (old code, run twice: identical)
pair 138 cases; 42 end in an error; 2197 files; sha256 92eac81a256b2001      (old functions, new code)
OLD FUNCTIONS: identical before and after
single 138 cases; 42 end in an error; 2195 files; sha256 40bf2c2551f233e5    (combine_and_write)
136 of 138 cases identical
calendar/nat_calendar_date/fresh {'files': (['meta.json'], []), 'root_exists': (True, False)}
service/nat_service_date/fresh {'files': (['meta.json'], []), 'root_exists': (True, False)}
```
In the two cases that differ, a date is missing and the folder is new. The error type and
text are the same, but the old path creates `meta.json` first. `combine_and_write` doesn't
create `root`, as required.

**Real-sized months:** I ran both paths on two tables with 1,184,347 and 1,178,006 rows. Each
written month has two parquet row groups, which the small tests don't cover.
The old path was the new commit's `combine` and `write_months`. The watched peak was 734 MB,
and the level stayed at 2.
```
same results: True same files: True ['meta.json', '2025-12.parquet', '2026-01.parquet'] [2, 2]
```

**Same results at different sizes:** months shared by the 12-, 29- and 58-month runs are
byte-identical, except the smaller run's last month (11 of 12 and 28 of 29 match). That month
is still open without the next table. The 58-month folder stores all 48,179,386 rows, and
only 2026-10 isn't complete. This compares new runs with each other, not with the old path,
which I didn't run at full size because it needs an estimated 8-9 GB.

## Errors that can be raised in a different order

With exactly one problem, the error type and text match the old path in every comparison
case. This isn't true of every possible table: the 138 cases don't include the ones in "Known
differences" below. With several problems, a different one may be raised first. For example:
- **A bad `date_meaning` or `meta.json`** is now reported before any problem in the tables:
  a bad station, missing column, duplicate or caller's error. Before, the table problem came
  first. With no tables, a bad `date_meaning` or `meta.json` is also reported first.
- **A bad table followed by the caller's own error:** the old path got every table first, so
  it raised the caller's error. Now the earlier table's error (station, column or type) comes
  first.
- **An impossible year** in a source date fails as soon as that table is read, so it can come
  before a later table's error, duplicates, or a problem found on the second `meta.json` read.
- **Types that parquet can't save** fail when the temporary file is saved. That is before
  later tables, duplicates or the second `meta.json` check. See the next section: for these
  types, the result can differ even when they're the only problem.
- **Problems with the temporary folder itself**, such as a full disk, can also come first.
  The old path doesn't use one.

Missing dates (`NaT`) are still reported after duplicates and `meta.json` problems, as today.
In all the input-check cases above, `root` isn't changed. `SourceError` messages, `__cause__`
and `__context__` don't contain raw values, and the tests check this.

## Known differences: tables that `normalise` can't produce

The results match only for `normalise` output: integer riders, and service hours 3-26 with
none missing. `normalise` can't produce any of the cases below. It always makes `riders`
`int64`, which rules out 1 and 3, and its service hours are always 3-26, which rules out 2. The controller decided to keep the code and limit the promise, and the design and
docstring now say so. `combine_and_write` doesn't check for these tables.

**The reviewer found the first two.** I missed both. I haven't rerun them, so this is what
the review says:

**1. Other object-type riders.** Object-type `riders` containing `None`, a mix of integers and
floats, or `Decimal` values give different hashes. With `None`, the parquet file is
different too. My object-type test covered only text and whole numbers.

**2. Duplicate keys that match across months.** The key uses `day * 32 + hour`. If a missing
`service_hour` or an hour of 32 or more makes keys in different months match, the old path
reports a duplicate. The new one succeeds, because it checks one month at a time. Duplicates
always share a month only when the hours are valid.

**3. Values parquet can't save (I found this one).** After committing, I ran the old code
from `d5f92d9` and the new code with an object-type `riders` column that mixed numbers and text (`object_types.py`, with output in `object_types.txt`):

| Case | Old path | `combine_and_write` |
| --- | --- | --- |
| Text in a month that gets written | `ArrowInvalid`, and `meta.json` already created | Same error type and text; `root` unchanged |
| **Text only in a partial month** | **Succeeds and writes November** | **`ArrowInvalid`; `root` unchanged** |
| Two text values, rows reversed | `ArrowInvalid` quoting the first in sorted order | `ArrowInvalid` quoting **the other value** |
| Object type, but all whole numbers | Writes November | Writes November |

- **Cause:** the design saves every row to temporary parquet files, but the old path saves only
  complete months, after sorting them. So the new function can fail on a month it wouldn't
  have written, and pyarrow can quote a different bad value.
- These four cases aren't in the test file or the 138-case comparison.
- **These errors can quote a raw value**, in both the old and new paths. They're pyarrow
  errors, not `SourceError`s, so the rule for `SourceError`s doesn't cover them. pandas
  type-conversion errors can do the same.

## Tests

87 more test cases, including 9 crash cases that now also run on `combine_and_write`.
- **The five tests named in the design:**
  - Matching: 40 cases (10 sets of tables, both date meanings, new and existing folders).
    Each compares exact bytes, so it also covers rows, types and schema. It checks result
    order, log messages, `attrs`, and that the caller's tables don't change.
  - Duplicates: 12 cases, including triples, a partial month, and a month with no source dates.
  - Shared dates without duplicates.
  - Bad later file: 14 cases, covering stations, a missing column, a missing date, an
    impossible year, `normalise` errors (including non-UTF-8) and `KeyboardInterrupt`. Each
    uses new and existing folders. They check that `normalise` errors and `KeyboardInterrupt`
    come through as the same objects.
  - Freeing tables: a weak reference and NumPy's traced memory, with automatic garbage
    collection off.
- **Also tested:** December 31 with tables in reverse order, no tables, settings checked
  before the first table, flags changed while tables are read, private `0700` temporary
  folders outside `root`, month-by-month deletion, a failed temporary write, and
  `KeyboardInterrupt` while writing.
- **Crash tests:** the four existing crash tests now run on both functions. For
  `combine_and_write`, the rows are split between two tables, so each month with more than
  one row comes from both. They also check that temporary files are removed.
  The simulated half-written file now only happens inside `root`. Otherwise it would hit
  `combine_and_write`'s temporary files first and never test the output. The test checks that
  it happened once, on `2026-11.parquet`.

### RED (before any code in `source.py` changed)
`~/.venvs/tdf-py314/bin/python -W error -m pytest -q -p no:cacheprovider tests/test_crowding_source.py`
```
FAILED tests/test_crowding_source.py::test_failed_temporary_write_leaves_root_unchanged[existing-interrupt]
FAILED tests/test_crowding_source.py::test_interrupt_while_writing_months_removes_temporary_files
FAILED tests/test_crowding_source.py::test_each_table_is_freed_before_the_next_is_requested
85 failed, 160 passed in 6.60s
```
These are the last lines of the output. All 85 failures had this error:
`AttributeError: module 'crowding.source' has no attribute 'combine_and_write'`. That was
expected, because the tests look the function up when they run. On the first run, two of the
85 failed because of my test instead: pytest rejects an empty `match`. I fixed that and reran,
which gave the output above. I added the two impossible-year cases after the first GREEN, so
they have no RED run. The "no early date check" mistake below covers the missing-date cases
but not these two.

### GREEN
Same command:
```
........................................................................ [ 29%]
........................................................................ [ 58%]
........................................................................ [ 87%]
...............................                                          [100%]
247 passed in 7.97s
```
The committed test file from `4f17969`, **unedited**, against the new code
(`... pytest -q -p no:cacheprovider <scratch>/old/test_crowding_source_old.py`, also with
`-W error`):
```
................                                                         [100%]
160 passed in 2.45s
```
Full suite, with the command you gave. Before, then after (after ran just before the commit):
```
1114 passed, 2 skipped, 38 warnings, 80 subtests passed in 112.09s (0:01:52)
1201 passed, 2 skipped, 38 warnings, 80 subtests passed in 116.44s (0:01:56)
```

### Deliberate mistakes (scratch copy; results in `mutants.txt`)
The tests caught 34 of 35, and the unchanged control passed. Those caught include:
- `enumerate`, `list(frames)`, a missing `del`, and zero-row views instead of copies
- duplicates checked per table, only in months with source dates, one month at a time (wrong
  total), or after writing starts
- creating `root` early, old `meta.json` flags, and flags or `meta.json` in the wrong order
- temporary files in the wrong place, not private, not removed, or removed at the wrong time
- grouping by calendar month, and wrong or missing source dates
- raw values in an error's `__cause__`, changing the caller's error, or changing its tables

**Not caught:** skipping the type conversion when temporary files are read. With pandas 3.0.6
and pyarrow 26.0.0, the files come back with all 50 stations and the right types, so it makes
no difference in these tests. I kept it because `History` does the same, and it doesn't rely
on that library behaviour.

## Measurements

**Method:** I used copies of Task 5's scripts, with one process per measurement.
- `watch.py` checks footprint, pressure and swap about every 4 ms. The longest gap between
  footprint samples in the completed runs was 14 ms. It stops its process, using its exact
  process ID:
  - at 2.5 GB when it starts at level 1 (1.1 GB at level 2)
  - if the level goes from 1 to 2, or reaches 4
  - if swap grows by more than 1 GB, at either level
  - if a run takes too long
- "Peak" below is macOS's lifetime peak footprint, which includes spikes between samples. In
  a check, it exactly matched `/usr/bin/time -l` (208,028,248 bytes). In the completed runs,
  it was within about 1 MB of the sampled peak.
- "Start" is the footprint just before `combine_and_write`, after imports.
- "Time" is for `combine_and_write`, including making or reading the tables.
- Swap is in MB (1 MB = 1,000,000 bytes) and covers the whole Mac, including other apps. The
  highest value during a run matched the value before or after it.
- Except for the stopped 12-month runs, each size was run only once.
- All the data is made up with Task 5's demand pattern. Real data may compress differently.
- There were 164 GB free on disk. Temporary data stayed well under 5 GB.

### 1. Writing, one made-up month at a time (about 830,000 rows)
Each table is one calendar month, so its 12-3 AM rows go in the previous service month.

| Months | Rows | Start | **Peak** | Time | Level before/after | Swap before/after |
| --- | --- | --- | --- | --- | --- | --- |
| 3 (started too soon; see below) | 2.45M | 72 MB | 508 MB | 2.7 s | 2 / 2 | 10,789 / 10,789 |
| 12 | 9.96M | 72 MB | **571 MB** | 11.1 s | 2 / 2 | 10,714 / 10,714 |
| 29 | 24.07M | 72 MB | **579 MB** | 27.4 s | 2 / 2 | 10,680 / 10,672 |
| 58 | **48.18M** | 72 MB | **638 MB** | 55.3 s | 2 / 2 | 10,663 / 10,518 |

- **It stays nearly flat:** 4.8 times as many rows added 67 MB to the peak. In the 58-month
  run, memory when the next table was requested levelled off at about 290-297 MB.
  The 638 MB peak came within the first 15 months, and nothing later went above it.
- **This size was measured, not scaled up:** 638 MB for 48.18M rows, against a 2.5 GB target.
  But the table was one month, not one year, so this doesn't include `normalise`.
- **The highest writing peak was 738 MB**, in a 12-month run that was stopped. It didn't finish,
  so its final peak could have been higher. Peaks vary between runs because freed memory isn't
  returned straight away. Use about 0.75 GB as a rough guide for writing, not a limit.
- For the 58-month run, saving tables until the last one arrived took 9.0 s, including the
  time to make them. Saving the last table and checking duplicates took 1.7 s, and writing the
  months took 44.7 s.
- **Temporary disk space:** 12.3 MB, 29.8 MB and **59.6 MB** for 12, 29 and 58 months. I
  measured this just before the months were written, when all the temporary files exist. The
  final 58-month output is 59.1 MB. The temporary folder was empty after each of these runs.
  I left out the 3-month figure, because it included files from the stopped run before it.
- **Month size:** the largest stored month had 853,666 rows (about 29 MB at 34 bytes per row).
  The real-sized comparison loaded months of about 1.18M rows, so loading one month is safe at
  these sizes.

### 2. Real path: `normalise` and `combine_and_write` on yearly `.csv.gz` files
The files were written one day at a time. At level 2, I can only run steps that should stay
under about 1 GB. Task 5 found that `normalise` needs 1.85 GB for a 10M-row file, so I used
smaller files.

| Files | Rows per file | Total rows | Start | **Peak** | Time | Level before/after | Swap before/after | Temp disk |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1.09M | 1.09M | 71 MB | 361 MB | 1.5 s | 2 / 2 | 10,502 / 10,502 | 1.6 MB |
| 2 | 1.09M | 2.19M | 71 MB | 406 MB | 2.9 s | 2 / 2 | 10,502 / 10,502 | 3.3 MB |
| 3 | 1.09-1.10M | 3.29M | 71 MB | 441 MB | 4.2 s | 2 / 2 | 10,502 / 10,502 | 4.9 MB |
| 5 | 0.91-1.10M | 5.29M | 71 MB | **432 MB** | 6.6 s | 2 / 2 | 10,502 / 10,502 | 7.9 MB |
| 1 | 3.02M | 3.02M | 71 MB | 809 MB | 4.4 s | 2 / 2 | 10,167 / 10,382 | 4.0 MB |
| 2 | 3.02M | 6.05M | 71 MB | 756 MB | 8.1 s | 2 / 2 | 10,373 / 10,587 | 8.1 MB |
| 3 | 3.02-3.04M | 9.09M | 71 MB | **866 MB** | 11.6 s | 2 / 2 | 10,579 / 10,691 | 12.2 MB |
| 5 | 2.53-3.04M | 14.64M | | **not measured** | | | | |

- **More files:** with the small files, the peak rose by 80 MB from one to three files, then
  levelled off; five files used slightly less than three. The 3M-row files gave 809, 756 and
  866 MB. That doesn't rise steadily, but the three-file run's memory between tables did (738,
  757, then 806 MB), and I couldn't check whether it levels off at five. The tables really are
  freed (the test checks), so I think this is memory the libraries haven't returned. I didn't
  prove that.
- **Five 3M-row files weren't measured.** Both attempts started at level 1 and were stopped
  when it rose to 2, at 755 and 733 MB. I didn't keep retrying on a Mac in use.
- **Full-size yearly files (about 10M rows each) weren't measured** with any number of files.

**Estimate for 48M rows through the real path: roughly 1.9-2.5 GB (scaled up, not measured).**
Most of it is `normalise` on one file, so it depends mainly on the biggest file.
- The low end is Task 5's measured `normalise` peak for one 10.08M-row file (1,848 MB).
  It doesn't include anything `combine_and_write` adds.
- The high end uses straight lines through my two file sizes, extended to 10.08M rows per
  file. They give 2,446 MB for one file, 2,035 MB for two and 2,416 MB for three. Each line
  has only two sizes, goes 3.3 times beyond the largest file, and varies between runs.
  I couldn't fit one for five files.
- **2.45 GB is just below the 2.5 GB target, with almost no margin.** So I can't say
  the full path meets the target. If the target matters for real files, please check the first
  full-size run with a watcher. It wouldn't be safe to run at level 2 under these rules.
  Reducing `normalise`'s memory was outside this story.

### Stopped runs, and a run that shouldn't have started

The Mac was at level 2 when you briefed me, but moved between 1 and 2 while I worked.
At level 1, my runs often coincided with a rise to 2, so the watcher stopped them. It stopped
five:

| Run (started at level 1) | Stopped after | Peak when stopped | Swap before / after |
| --- | --- | --- | --- |
| 12 months | 6.6 s | 637 MB | 10,982 / 10,974 |
| 12 months, second try | 9.7 s | 738 MB | 10,949 / 10,940 |
| 1 month | 1.0 s | 312 MB | 10,789 / 10,789 |
| 5 files of about 3M rows | 2.0 s | 755 MB | 10,691 / 10,691 |
| 5 files of about 3M rows, second try | 1.3 s | 733 MB | 10,728 / 10,728 |

All five ended at level 2. A rise on its own doesn't prove my run caused it: the level also
rose with nothing of mine running.

- **My mistake:** after the second stop, I said I wouldn't restart right after a pressure stop,
  because a run that starts at level 2 isn't stopped for staying there. Then I put the 1- and
  3-month runs in one loop. The 1-month run was stopped, and the loop started the 3-month run
  straight away at level 2. It peaked at 508 MB and finished. The level stayed at 2 and swap
  didn't grow. The written limits for level 2 allowed it, but it got around the level 1 stop.
  Don't count it as a properly run measurement. The flatness results above don't use it.
- **Fix:** the watcher now won't start a run for two minutes after a stop, unless the
  stop was a timeout, or while temporary files are left behind. I checked that it refused an
  immediate restart. The runs after that followed this rule, and any sequence ended at the
  first failure. After each wait I made one attempt under the rules for that level. I
  didn't wait for a particular level. Every run that finished after this fix started at level 2.
- The second 12-month try started soon after the first stop, before I'd added this wait. It
  started at level 1, so the level 1 rules applied, and it was stopped.
- **Waiting:** the planned waits added up to about 8 minutes.
- The watcher worked each time. No run reached level 4, and the limits for swap growth,
  memory and time were never reached. Swap rose by about 215 MB during each of the first two
  3M-row runs and 112 MB during the third. I can't tell how much of that was mine.
- **Forced stops:** the watcher uses SIGKILL, which Python can't clean up after. I deleted
  what was left behind after each stop. A `kill -9`, crash or power cut during real use could
  also leave private temporary files behind. The requirement only covers Python errors.

## Self-review

- **Same results:** I found no differences for `normalise` output, and neither did the
  reviewer. This covers both date meanings, and new and existing folders. Some test and
  comparison cases use tables `normalise` can't produce, and those match too, apart from the
  `root` difference above. **That doesn't mean every table matches.** My original report said
  values parquet can't save were the only difference. That was wrong: the reviewer found two
  more kinds (see "Known differences").
- **Safety:** the input errors tested don't change `root` or leave temporary files, and their
  `SourceError`s don't reveal raw values. The crash tests found no point in the writing step
  where an incomplete month looked complete. They simulate failures at file replacements,
  including a half-written month. They don't test a power cut.
- **Memory:** nothing in the function keeps the last table when it requests the next one. The
  test checks both the table and NumPy's memory. The caller's generator must not keep its
  tables either, and the docstring says so.
- **Warnings:** none in this file's tests with `-W error`. The full suite still has the same
  38 as before.
- **Scope:** I didn't change `History`, the stored format, or any other files. There are no new
  dependencies or settings, and only the one memory test the design asks for.

## Concerns

1. **Full-size yearly files are the main risk.** They weren't measured, and the estimate is
   close to the 2.5 GB target. Most of it comes from `normalise`.
2. **Five 3M-row files weren't measured,** so the file-count result above one million rows per
   file is incomplete.
3. **The three-month run started too soon.** Details are above.
4. **SIGKILL leaves temporary files behind.** They're in a private folder in the system's
   temporary folder, with a name starting `crowding-`.
5. **Tables that didn't come from `normalise` can give different results, sometimes without an
   error.** The function doesn't check for this. See "Known differences".
6. **If the normal temporary folder is inside `root`**, the temporary files would be inside
   `root` too. The code uses Python's default folder, as designed, and doesn't check for this.
   That would only happen with an unusual `root`.

## Temporary files

I kept my scripts and saved output in the folder below, outside the repo. **I didn't create
everything there, as I first said.** The deliberate-mistakes run also left three small
folders in the system's temporary folder. They're now deleted (see "Fix round 1"). Normal
test runs also used the system's temporary folder. My scratch files are in:
`/private/tmp/claude-501/-Users-dhruvshah-transit-demand-forecasting--claude-worktrees-relaxed-knuth-1dbdbf/7799fdfc-84b3-4416-9f70-5fca2ea8944a/scratchpad/task5b`
- **Kept for S12-05c:** `data/root58`, the 58-month, 48.18M-row output (about 56 MiB on disk).
  The design says measurement 1 also makes the `History` test data.
- **Scripts:** `snapshot.py`, `compare.py`, `mutate.py`, `mem.py`, `watch.py`, `bench.py`,
  `object_types.py`, `clean.py` and `check_leftovers.py`. `clean.py` deletes files by full path,
  and only inside this folder. `check_leftovers.py` can delete only the three leftover folders
  in "Fix round 1", and only if every check passes.
- **Saved output:** `old_pair_1.json`, `old_pair_2.json`, `new_pair.json`,
  `new_single.json` (about 1.3 MB each), `red.txt`, `green.txt`, `green1.txt` (an earlier
  passing run), `full_before.txt`, `full_after.txt`, `mutants.txt`, `parity.txt`, `object_types.txt`,
  `check_leftovers.txt`, `fix1.txt`, `m1_*.txt`,
  `m2_*.txt`, `m2s_*.txt`, `gen_*.txt`, `gen3_*.txt`, `marks.tmp` and
  `last_pressure_stop.txt`. Stopped runs and the run that started too soon say so in their
  names.
- **Copies:** `old/` (`source.py` from `d5f92d9` and `af1f66c`, and the old test file) and `copy/` (a small copy of the
  code for testing deliberate mistakes; its `source.py` has the last mistake). `tmp/` is empty.
- **Deleted**, using Python and full paths: the made-up raw yearly files, the other output
  folders (`root1`, `root3`, `root12`, `root29`, `rootf*` and `parity_*`), and the stopped
  runs' temporary folders.
- A shell mistake also created an empty `/tmp/.unused`. I checked it was empty and deleted it.
  I didn't change Task 5's files.

## Fix round 1

Commit `854d01f` changes only `crowding/source.py` (5 lines added, 2 removed). I didn't change
any logic or tests, or run the full suite or any measurements.

1. **Docstring:** `combine_and_write` now says its results match `combine` then `write_months`
   for tables from `normalise`: integer riders, and service hours 3-26 with none missing. It
   also says other tables may give different results and that it doesn't check for this.
2. **Comment:** duplicates always share a month because `normalise` only allows valid hours.
3. **This report:** I corrected the status, commits, errors, same-results, concerns and
   temporary-files sections. "Known differences" now includes the reviewer's two findings and
   says who found them.
4. **Leftover folders:** I checked all three, and then deleted them.

**The logic hasn't changed.** I compared the parsed code from `af1f66c` and the new version,
without docstrings (parsing already ignores comments):
```
same code without docstrings and comments: True
```
Tests: `~/.venvs/tdf-py314/bin/python -W error -m pytest -q -p no:cacheprovider tests/test_crowding_source.py`
(with `PYTHONDONTWRITEBYTECODE=1`; output in `fix1.txt`)
```
........................................................................ [ 29%]
........................................................................ [ 58%]
........................................................................ [ 87%]
...............................                                          [100%]
247 passed in 8.82s
```

**Leftover folders** (all in `/var/folders/sx/38j8fc8x40bfql4bvsjrw4yc0000gn/T/`):

| Folder | Created | Only file | Matching test |
| --- | --- | --- | --- |
| `crowding-2up0p7ef` | 08:35:31 | `2026-07/0.parquet`, 4 rows | `test_flags_changed_while_tables_are_read_are_kept` |
| `crowding-cuz0750k` | 08:35:31 | `2026-12/0.parquet`, 4 rows | `test_combine_and_write_allows_shared_dates_without_duplicates` |
| `crowding-wlz1yypf` | 08:35:30 | `2025-11/1.parquet`, 4 rows | `test_combine_and_write_completes_december_31_from_the_next_table` |

- **Cause:** the "temp folder not removed" mistake used `delete=False`. These three tests call
  `combine_and_write` but don't use the `temp_folder` fixture, so their folders went in the
  real temporary folder. The months that were written had already been removed, so only an
  unwritten month was left in each.
- **Timing:** file times put the mutation run at 08:33:45-08:38:26 (when `mutants.txt` was
  created and last changed). The folders were created within a second of each other, in that
  time. The log has no time for each mistake. This one came after the control and 12 others,
  at about 8 s each, which puts it at about 08:35:30.
- **Checks before deleting:** `check_leftovers.py` checked that each one was a real folder
  with no symlinks, that I owned it and everything in it, and that its permissions were `0700`.
  Everything inside had to be created and last changed during the run. The folder could
  contain only the expected month folder and file. I rebuilt the expected rows using the same
  made-up data calls as that test, and the rows, order and types had to match exactly. All
  three passed every check, first in a check-only run.
- **Deleting:** the script checked each folder again just before deleting it with Python's
  `shutil.rmtree` and its full path. Nothing else in the temporary folder was deleted as part
  of this cleanup. The check script made and removed its own short-lived folders there. I
  listed `crowding-*` folders in that folder and `/private/tmp`, before and after:
```
before:
['crowding-2up0p7ef', 'crowding-cuz0750k', 'crowding-wlz1yypf']
   deleted /var/folders/sx/38j8fc8x40bfql4bvsjrw4yc0000gn/T/crowding-2up0p7ef | exists now: False
   deleted /var/folders/sx/38j8fc8x40bfql4bvsjrw4yc0000gn/T/crowding-cuz0750k | exists now: False
   deleted /var/folders/sx/38j8fc8x40bfql4bvsjrw4yc0000gn/T/crowding-wlz1yypf | exists now: False
after:
[]
```
  These are the relevant lines. The full script output is in `check_leftovers.txt`, which
  doesn't include the before and after lists.
- **Why I missed them:** my first cleanup check listed `/tmp/crowding-*` and
  `$TMPDIR/crowding-*` in one command. Nothing matched the first pattern, so zsh cancelled
  the command and never checked the second. My script still printed "none left". I took that as
  a clean result even though the error was in the output. This time I used Python.

**Left alone:** the description at the top of `source.py` still says `combine_and_write` "gives
the same results". It comes right after the steps that start with `normalise`, and it wasn't
one of the requested changes, but it doesn't state the limit itself.
