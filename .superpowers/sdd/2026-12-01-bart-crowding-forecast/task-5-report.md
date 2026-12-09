# Task 5 report: section forecasts and the baseline

**Status:** DONE_WITH_CONCERNS (memory: see "Memory and time").
**Commit:** `d5f92d9` `feat(crowding): section forecasts and past-average baseline` (base `62ced35`).

## What I built

**`crowding/sections.py`** (new, 271 lines):
- **`shares`** makes one pass over `history_start` to `last_full_day`, 28 days at a time
  (`READ_DAYS`). It fills two small arrays: counts by (origin, day type, hour and
  destination) and seen cells by (origin, hour and destination). It never copies the full
  table. Each window date's day type is worked out once.
- **`split`** checks both tables in full, including zero-rider rows, then sorts and merges
  them. Output has Task 2's column types, including the fixed station categories. So a
  station outside the 50 codes is a `ValueError`.
- **`reconstruct`** is the only function that calls `assign`. The forecast and baseline
  use it, and Task 6 should use it for the reconstructed actuals.
- **`baseline_sections`** reads only the days it needs (one read per run of consecutive
  days) and reconstructs them once. It adds up the riders and divides by `n`.
- `NoShares` (has `.origin`, can be pickled) and `UnassignedRiders` are `RuntimeError`s,
  so a `ValueError` check can't catch them by accident. Their messages contain no ridership.

**`crowding/stations.py`**: added the public `comparable_days_for`. `comparable_days` and
`baseline_stations` now use it, and the private helper `_past_other_holidays` is gone.

### Choices where the rules left room
1. **Whole riders:** `reconstruct` enforces exactly 0 unassigned when every input rider
   count is whole. Otherwise it uses your tolerance. A NaN `unassigned` also fails.
2. **Window before `history_start`:** `shares` raises `ValueError` if the chosen weeks
   start before `history_start`. Otherwise, it would count riders that the seen cells
   leave out. `normalise` already drops those days, so this only matters if the setting
   changes.
3. **Shares slightly off 1:** shares may be off by up to 1e-9, which is more than
   rounding. `split` divides each group by its own total so riders stay whole.
4. **Extra `split` checks:** dates with a time of day, missing dates, and hours that
   aren't whole numbers from 3 to 26 are `ValueError`s.
5. **Brief's baseline test:** "A>B" can't be stored in `History`, which allows only the 50
   real codes. I used `EM>MT` and kept hour 22, n=4 and 40 -> 10.0. The test uses 40
   riders at each of exit hours 22 and 23, which puts exactly 40 on the section at 22. It
   checks that with `reconstruct` first.

## Files changed
- New: `crowding/sections.py`, `tests/test_crowding_sections.py`
- Changed: `crowding/stations.py`, `tests/test_crowding_stations.py`

## TDD evidence

`PY=~/.venvs/tdf-py314/bin/python`

**RED 1 (stations):** `$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py -k "comparable or baseline or bad_days"`
```
E   ImportError: cannot import name 'comparable_days_for' from 'crowding.stations' (/Users/dhruvshah/transit-demand-forecasting/.claude/worktrees/relaxed-knuth-1dbdbf/crowding/stations.py)
1 error in 1.49s
```
Expected: the function didn't exist.

**GREEN 1:** same command
```
11 passed, 57 deselected in 2.20s
```
I also hashed the station baselines (9,200 rows) and comparable days before and after the
change, on a made-up 16-month history. Both runs printed this line, and `cmp` found no
difference. The second hash covers comparable days:
```
9200 6ed8014d388c0ca6fc98f8a48f2818e0fabca316c4a6644040f6110ca2ec7ac5 a16c1a688f50a41131d5db1e23365e5e5d304ee691f10ad7bb9ca3d3df1b9f8f
```

**RED 2 (sections):** `$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_sections.py`
```
E   ImportError: cannot import name 'sections' from 'crowding' (/Users/dhruvshah/transit-demand-forecasting/.claude/worktrees/relaxed-knuth-1dbdbf/crowding/__init__.py)
1 error in 0.63s
```
Expected: there was no module. This doesn't show what each test checks, so I ran the same
command with stubs whose functions only raise `NotImplementedError`:
```
95 failed, 6 errors in 3.95s
```
Expected: all 101 tests failed. The 6 errors are fixtures that call a stub.

**First real run: 1 failed, 100 passed.** The failure was a bug in my test. A category
column read from parquet is read-only, so `scramble_from` couldn't edit it. I converted
it to text in the test. The module didn't change for this.
```
E       ValueError: assignment destination is read-only
FAILED tests/test_crowding_sections.py::test_nothing_after_the_cutoff_changes_any_result
1 failed, 100 passed in 7.33s
```

**GREEN 2:** RED 2's command, on the final code
```
101 passed in 8.06s
```

**Deliberate mistakes:** I ran 39, one at a time, restoring the file after each
(`cmp` confirmed this). 36 were in `sections.py` and 3 in `stations.py`. 38 were caught.
- The other was removing the `int8` casts in `_count_riders`. It changed nothing, because
  NumPy already widens the codes. That made the casts and their comment wrong, so I
  removed them and reran the section tests (GREEN 2). After that cleanup, which
  also removed spare parentheses from the hour check, I removed this one from the list. I
  reran the other 38 on the committed code, and **all 38 were caught**. Afterwards
  `git diff --stat HEAD` was empty. (The first rerun stopped after 30, before making its
  next edit, because it was still looking for those parentheses. I fixed the script and
  reran all 38.)
- The other mistakes included alpha on unseen cells, no fallback, the fallback after
  alpha, zero riders counted as seen, and dividing by the days present instead of `n`.
  They also included skipping the rider check (forecast or baseline), letting a NaN pass,
  and reading up to the cutoff.
- `History` doesn't hold the open day, so reading up to the cutoff can't change a result.
  The test that checks which days are read caught it.

**Full suite**, once before the commit, on the code that was committed:
`$PY -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider`
```
1114 passed, 2 skipped, 38 warnings, 80 subtests passed in 110.34s (0:01:50)
```
That is the expected 1,012 plus 102 new tests (101 section tests and 1 station test), with
the same 38 warnings.

**Both changed test files, after the commit:**
`$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_sections.py tests/test_crowding_stations.py`
```
169 passed in 46.52s
```
The new section tests take about 8 s, including the real Prophet fits.

## Memory and time

**Data:** a made-up 2025 file with 10,078,749 rows (gzipped, as I expect the real files to
be). All 60,000 hour, origin and destination combinations were possible. Station sizes
were skewed (log-normal), hours had commute peaks, and weekends were quieter. I set the
daily rider total to give the row count I wanted, so it isn't realistic (76,309 expected
riders per weekday).

**Method:** each measurement ran in its own process. A watchdog sampled memory about every
4 ms. It would have killed any run that reached 3.8 GB or critical memory pressure, but
no run did. Parquet inputs and a fixed network were loaded as needed.
- **"Peak" is the physical footprint**, which includes compressed memory. This Mac was
  already busy, with about 9.4 of its 10 GB of swap in use. Pressure reached level 2
  (warning) during several runs. RSS misses compressed pages: `normalise` had max RSS of
  1,189 MB but a footprint of 1,850 MB. Use the footprint for planning.
- "Before" is the process's footprint when the step starts. It includes memory that
  earlier steps freed but hadn't returned to macOS. "Added" is peak minus before.
- Max RSS below is from `/usr/bin/time -l` for the whole process, except where it says
  "in step". A step's own RSS is sampled, so short spikes could be missed.
- Each size was run only once or a few times, so treat these as estimates.

| Step | Rows | Time | Before | Peak footprint | Max RSS |
| --- | --- | --- | --- | --- | --- |
| 1. `normalise` | 10.08M | 2.76 s | 73 MB | 1,848 MB | 1,189 MB |
| 2a. `combine`, 2 frames (1 month each) | 1.63M | 0.09 s | 253 MB | 418 MB | 421 MB |
| 2a. 2 months each | 3.31M | 0.24 s | 349 MB | 735 MB | 697 MB |
| 2a. 3 months each | 5.00M | 0.29 s | 454 MB | 929 MB | 855 MB |
| 2a. 4 months each | 6.71M | 0.53 s | 559 MB | 1,390 MB | 1,028 MB |
| 2b. `write_months` after `combine` | 1.63M | 1.46 s | 424 MB | 540 MB | 589 MB |
| 2b. | 3.31M | 2.97 s | 774 MB | 874 MB | 811 MB |
| 2b. | 10.08M | 9.41 s | 1,753 MB | 1,880 MB | 1,204 MB |
| 3a. `History.until` (8 runs) | 10.05M | 0.21-0.43 s | 69-71 MB | 879-916 MB | 773-952 MB in step |
| 3b. then `station_days()` | 10.05M | 0.32 s | 915 MB | 1,291 MB | 921 MB |
| 4. `shares(26, 1)` (2 runs) | 10.05M | 0.82-0.83 s | 978-990 MB | 1,119-1,131 MB | 820-1,145 MB in step |
| 5a. March `split` only | 1.80M output | 0.23 s | 599 MB | 764 MB | 800 MB in step |
| 5a. then `section_forecast`, first call | 1.80M trips | 0.94 s | 774 MB | 1,142 MB | 1,068 MB in step |
| 5a. `section_forecast`, second call | 1.80M trips | 0.70 s | 1,142 MB | 1,176 MB | 998 MB in step |
| 5b. March `baseline_sections(n=8)`, first call | history 10.05M | 0.83 s | 998 MB | 1,516 MB | 1,082 MB in step |
| 5b. second call | history 10.05M | 0.52 s | 1,190 MB | 1,204 MB | 1,011 MB in step |

Notes:
- The 10.05M-row year is the 10.08M-row year up to a cutoff of 2025-12-31, without its open
  day. Steps 3-5 build on `History.until`, so their "before" includes it. The 3a range
  covers all eight runs at this size: one in 3b, five in 4 (the 28-day reads twice and
  the three other `READ_DAYS` values once each), one in 5a and one in 5b. The fit used
  four of their peaks, including the lowest and highest, plus nine at smaller sizes.
- In 2b, "before" includes memory left over from `combine`. The process's whole peak is
  the maximum of the two steps, 1,880 MB at 10.08M rows.
- 5a uses 2,000.3 riders for all 50 stations every day, and all 173,814 share rows. First
  calls also build the assignment matrix, which is then kept.
- **`READ_DAYS` for `shares`, same data:** 7 days: 1.96 s, adds 78 MB. 28 days: 0.82 s,
  adds 141 MB. 91 days: 0.69 s, adds 401 MB. 366 days: 0.43 s, adds 418 MB. I kept 28.

### Estimates for all 48M rows (4.8 years)

For steps that grow with the total rows, I fitted a straight line (least squares) to peak
footprint against rows at several sizes, then used it at 48M. The fit includes the
process's fixed overhead. I measured `History` at 2.48M, 5.00M, 7.54M and 10.05M rows by
changing the cutoff. Some steps also used 5.86M and 7.92M. **This projects almost 5
times beyond the largest size measured (7 times for `combine`)**, so each could be well
off. None of the 48M peaks was measured.

| Step | Grows with total rows? | Fit | Estimate at 48M | Over 4 GB? |
| --- | --- | --- | --- | --- |
| `normalise` | **No**, only with its one file | 172 MB per M file rows + 142 | 1.85 GB for a 10M-row file | No, on its own |
| `combine` | **Yes** | 184 MB/M + 101 | **8.9 GB** (4 sizes) | **Yes, very likely** |
| `combine` + `write_months`, one process | **Yes** | 156 MB/M + 317 | **7.8 GB** (3 sizes) | **Yes, very likely** |
| `History.until` | **Yes** | 76 MB/M + 136 | **3.8 GB** (6 sizes) | **Too close to call** |
| `History.until` + `station_days()` | **Yes** | 108 MB/M + 204 | **5.4 GB** (4 sizes) | **Yes, likely** |
| `History.until` + `shares` | **Yes**, but `shares` itself adds only 6 MB/M + 78 (about 0.37 GB) | 80 MB/M + 317 | 4.2 GB (3 sizes) | **Likely, because of `History`** |
| `History.until` + `baseline_sections`, first call | **Yes**, mainly `History` | 83 MB/M + 682 | 4.7 GB (2 sizes only, so the fit has no error check) | **Likely, because of `History`** |
| `split` and `section_forecast` | **No** (grow with target days and share rows) | none | about 0.58 GB added by this process's steps together | Not alone, but yes after `History.until` |

- **`combine` is the biggest, at about 8.9 GB, more than this Mac's memory.** Its
  duplicate check also uses a hash table. I think that table grows in jumps, not smoothly,
  so the real peak could be higher or lower. The two estimates cover different runs:
  `combine` alone has a higher one than `combine` then `write_months`. That can't be
  right, because the second includes the first, so the difference shows how uncertain
  they are. Treat this as roughly 8-9 GB, not a precise number.
- **`write_months` isn't the main problem.** It added 100-127 MB at all three sizes. But
  it still needs the whole combined table in memory, about 1.6 GB at 48M rows. I didn't
  measure it in a fresh process.
- **`station_days()` copies the trips:** `trips[... .isin(...)]` selects almost every row.
  It added 34 MB per million rows, the same as the table's size (34 bytes per row). That
  is another 1.7 GB or so at 48M rows. Both `forecast_stations` and `baseline_stations`
  call it.
- **`History.until` briefly holds the monthly tables and the joined table.** At 34 bytes
  per row, the final table is 1.63 GB, and both together would be about 3.3 GB. The
  rest of the estimate is the process and memory that isn't returned straight away.
  Some is reused later: the footprint fell to about 710-720 MB after `shares` with 28-day
  reads at 10M rows, so later peaks may be lower than estimates that add steps together.
- **Holding the yearly tables:** if a caller normalises five files and keeps them all for
  `combine`, the last `normalise` also runs with the others in memory. At 10M rows each,
  four of them add 1.4 GB to its 1.85 GB, about 3.2 GB in total. I worked that out from
  the table size; I didn't run it.
- **Time at 48M (rough, from the `READ_DAYS` timings):** every 28-day read checks the dates
  of all rows, so `shares`' time grows faster than the rows. I expect about 10 s per call.
  If Task 6 calls it 72 times (12 months x 6 settings), that's roughly 12 minutes. This
  isn't measured. If `History` later reads by month, it should be faster.
- **Conclusion:** `combine` and `station_days()` are likely to go over 4 GB, and so is any
  process that runs `shares` or the baseline after `History.until`. `History.until` alone
  is about 3.8 GB, too close to the limit to call safe. I didn't change Task 2's code.
  Please add the memory story before Task 6. It should cover `combine`/`write_months`,
  `History` loading and `station_days()`.

## Self-review

- **Row-by-row checks:** separate plain-Python versions of `shares` (9 settings, including
  a fractional `alpha`), `split` (Thanksgiving week) and `baseline_sections` (n=1, 4 and
  8, with both kinds of holiday) match the real code to 1e-12. The `split` and
  baseline versions use the production `day_type` and `comparable_days`, which have
  their own tests. The baseline one also uses `assign`, once per past day, without the
  combined call.
- **Fairness:**
  - Both methods use the same `History`, `day_type`, `reconstruct` and network argument.
    `reconstruct` is the only function that calls `assign`.
  - The same-network test makes file reads fail. With station totals and that day's own
    shares, the forecast matches the reconstructed actuals on both networks. With that
    day as its only comparable day, so does the baseline. Slower trains change the
    hours but not section totals, and the test checks both. The results have no
    hash, so this checks behaviour, as you asked.
  - **One difference to know about:** `shares` uses only days since `history_start`, while
    the baseline (like `baseline_stations`) can use any stored day. These are the same
    today, because `normalise` drops earlier days.
- **Future data:** the test changes the open day (including its hours after midnight) and
  every later month. It adds new cells and a station with no earlier riders, and deletes
  some rows. It then deletes the later files. Every result stays exactly the same:
  `shares` (4 settings), real Prophet station forecasts, `section_forecast` (with its
  counts) and `baseline_sections` (n=4 and 8). A later cutoff does see the changes. Only
  Prophet is fitted here; Task 4 tests SARIMA for this.
- **Memory and simplicity:** there are no caches in `sections.py`. `Network` still caches
  its own assignment matrices, as before. I added no settings, command-line tools or
  memory/timing tests. Those decisions are covered under "Choices where the rules left room".

## Concerns

1. **Memory (needs a decision before Task 6):** see the estimates above. `combine`,
   `station_days()` and the steps after `History.until` are likely to go over 4 GB.
2. **`shares` time:** roughly 10 s per call at 48M rows (see above). Task 6 may want to
   count the history once and reuse it for different `alpha` values and `weeks`. I didn't
   add that, because nobody asked for it and it would mean keeping tables between calls.
3. **Whole riders with an extreme total:** the exact-zero rule relies on whole numbers
   that a float can store exactly. Absurdly large forecasts could be whole but too big
   for exact sums, so they would raise `UnassignedRiders`. Real totals are far smaller.
4. **Huge `alpha` values:** one near the largest possible float, such as 1e308, could
   overflow. I didn't handle that; the config uses 0 and 1.

## Temporary files

I left these outside the repo, as you asked:
`/private/tmp/claude-501/-Users-dhruvshah-transit-demand-forecasting--claude-worktrees-relaxed-knuth-1dbdbf/7799fdfc-84b3-4416-9f70-5fca2ea8944a/scratchpad/task5`
- Scripts: `baseline_snapshot.py`, `mutate.py`, `bench.py`, `watch.py`, `calm.sh`,
  `fit.py`.
- Saved output and copies: `before.txt`, `after.txt`, `red1.txt`, `red2.txt`,
  `red3.txt`, `green1.txt`, `mutants.txt`, `mutants2.txt`, `full.txt`, `marks.tmp`, `err.tmp`,
  `sections.py` and `stations.py`. Both copies are from before the `int8` cleanup.
- `data/`: the made-up raw file (about 39 MB), parquet copies (`norm.parquet` and
  `shares.parquet`) and `root1`, `root2` and `root6`.
