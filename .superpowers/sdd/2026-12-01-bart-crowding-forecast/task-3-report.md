# Task 3 report: network, paths and rider assignment

**Status: DONE.** Commit `4e6e1e3` `feat(crowding): network and rider assignment` on
`feature/bart-crowding`. Not pushed.

## What I built

**`crowding/network.py`**
- **Loading:** `load_network` checks the whole file. `ValueError` messages name the file
  and the problem. `.sha256` is the hash of the exact bytes.
- **Times:** stored as whole **milliseconds**. This fixed unit is explained in the module
  docstring. Whole and half seconds convert exactly, even from minutes rounded to 6
  decimals. Ties are therefore exact, and a start at exactly 60 minutes never spills into
  another hour. Offsets must increase by at least 1 ms.
- **Paths:** an exact Dijkstra search over (pattern, position). It compares (time,
  transfers, station codes, **one pattern ID per section**). Using one ID per section also
  decides where to transfer when the patterns and total time are the same. The docstring
  explains why the station-code tie-break is safe. Each origin and day type is searched
  once, then cached.
- **`direct`:** compares every direct pattern and uses the unweighted median of their times.
- **`assign`:** one sparse matrix per (day type, hour meaning), cached on the network.
  - Weights are milliseconds out of an hour, so sums for whole riders are exact.
  - Duplicate keys are added in a fixed order, and totals use `math.fsum`. Row order
    can't change even the last decimal place.
  - **(Replaced in fix round 1, below.)** `unassigned` uses the matrix that was actually applied, averaged over **every** section
    of each path. The first section alone would be a weak check, because in entry mode it
    never splits across two hours. A test deletes one weight from the cached matrix and
    checks that `unassigned` goes above 0. Limits: equal gains and losses on one path could
    cancel out, and the check reads the matrix, not the final output table. The slow
    reference test covers the output table.
  - `NoPath` is a `RuntimeError`, not a `ValueError`. It can be pickled, so Task 6's worker
    processes can return it.
  - An unknown station with riders raises `NoPath`, even on a same-station trip.

**`scripts/build_bart_network.py`**
- It uses only the standard library. A test runs the real command with `python -S`, which
  hides installed packages, under two hash seeds.
- Pattern IDs are `FIRST-LAST-` plus the first 12 hex digits of a hash of the stations and
  offsets. They don't depend on file order or the rest of the feed.
- It writes a temporary file, then uses `os.replace`. Every failure test starts with an
  existing output file and checks that it's unchanged with no temporary file left behind.
  The missing and broken zip tests instead check that no output is created.
- It prints the chosen date and number of trips for each day type.

**Where I had to interpret the rules**
1. **After midnight:** if a trip *first departs* before 03:00, all its times move forward
   24 hours. A trip written 02:50 then 03:00 becomes 26:50 then 27:00, so the build exits 1.
   Shifting each stop separately would wrongly show hour-3 service. Times that go backwards
   within a trip also exit 1. Arriving at the last stop after hour 26 is fine.
2. **Stop mapping:** checked for **every** trip in the feed. Stop times are only parsed for
   trips on the chosen dates. Those trips need both times at every stop.
3. **All 50 stations:** checked on the kept patterns, combined across the three day types.
   This doesn't guarantee that every pair connects on every day type. If it doesn't,
   `assign` raises `NoPath`.
4. **Dates with no active services** count when finding the most common set. If that empty
   set wins, the build exits 1 (`no trips run on ...`).
5. **Other feed problems that exit 1:** duplicate trip IDs, duplicate or invalid
   `stop_sequence` values, unknown trip IDs in `stop_times.txt`, and rows with the wrong
   number of fields. A kept pattern whose median times don't keep increasing also exits 1,
   because `load_network` would reject it.

## Files changed (12, all new)

- `crowding/network.py` (505 lines)
- `scripts/build_bart_network.py` (391 lines)
- `tests/test_crowding_network.py` (907 lines)
- `tests/fixtures/crowding/toy_network.json`
- `tests/fixtures/crowding/gtfs_small/`: `calendar.txt`, `calendar_dates.txt`,
  `feed_info.txt`, `frequencies.txt`, `stop_times.txt`, `stops.txt`, `trips.txt`
- `tests/fixtures/crowding/gtfs_small_network.json`: the expected builder output. **The
  brief doesn't list this file**, but the byte-for-byte test needs it.

**The expected output isn't a snapshot of the builder.** Before the builder existed, the
throwaway `make_fixture.py` wrote both the GTFS files and this JSON from one made-up trip
list. It doesn't import the builder, and I chose its median hop times by hand. I did write
both, so a shared misunderstanding is possible. Its pattern-ID and JSON formats were
planned to match the builder. The test replaces only `FEED_SHA256` with the zip's hash. The
builder's output matched the first time that test ran. If the fixture changes, this file
must be updated too.

## TDD evidence

Focused command for every focused run below (some also used `--durations=N`, and output was
piped through `tail` or `grep`):
`~/.venvs/tdf-py314/bin/python -m pytest -q -W error -p no:cacheprovider tests/test_crowding_network.py`

**RED 1: network tests.** Expected, because `crowding/network.py` didn't exist:
```
E   ImportError: cannot import name 'network' from 'crowding' (/Users/dhruvshah/transit-demand-forecasting/.claude/worktrees/relaxed-knuth-1dbdbf/crowding/__init__.py)
ERROR tests/test_crowding_network.py
1 error in 1.24s
```
After RED 1, and before writing the module, I replaced a badly written floating-point tie
test with two clear ones.

First run with the module:
```
FAILED tests/test_crowding_network.py::test_pattern_ids_break_the_last_tie[False]
FAILED tests/test_crowding_network.py::test_pattern_ids_break_the_last_tie[True]
2 failed, 82 passed in 4.58s
```
The **test** was wrong: changing trains took 25 minutes, which really was faster than 30. I
changed the test's offsets, not the module.

**GREEN 1:**
```
84 passed in 2.16s
```

**RED 2: builder tests.** Expected, because the script didn't exist:
```
E   FileNotFoundError: [Errno 2] No such file or directory: '/Users/dhruvshah/transit-demand-forecasting/.claude/worktrees/relaxed-knuth-1dbdbf/scripts/build_bart_network.py'
1 error in 1.23s
```
I then fixed two test mistakes, without changing the builder:
- The test loader didn't add the module to `sys.modules`, which dataclasses need:
  `AttributeError: 'NoneType' object has no attribute '__dict__'. Did you mean: '__dir__'?`
- Some tests used `EMBR` as a stop ID, but the fixture deliberately uses platform `E1` with
  parent `place_EMBR`. The three full error messages I read all said
  `cannot match 1 stops to a BART station: EMBR`. Output was cut off for the rest, but all
  10 passed once I changed the stop to `WOAK`. I also tidied `BAD_FEEDS` in that edit.
```
10 failed, 113 passed in 2.49s
```

**GREEN 2:**
```
123 passed in 2.36s
```

**RED 3: found in self-review.** `NoPath` had its own three-argument `__init__`, so it
couldn't be unpickled:
```
E       TypeError: NoPath.__init__() missing 2 required positional arguments: 'destination' and 'day_type'
FAILED tests/test_crowding_network.py::test_no_path_errors_can_leave_a_worker_process
1 failed, 124 passed in 2.90s
```

**GREEN 3:**
```
125 passed in 2.22s
```
In the same edit, I changed `hours % 1 == 0` to `hours == np.floor(hours)` and added an
infinite-hour test. I expected a NumPy warning, but the new test **passed with the old code
too**. That change wasn't test-driven and didn't fix a known bug. Afterwards I only wrapped
one long line in the tests.

**Full suite, before committing:**
`~/.venvs/tdf-py314/bin/python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider`
```
893 passed, 2 skipped, 38 warnings, 80 subtests passed in 71.79s (0:01:11)
```
That matches the expected 768 plus 125 new tests, with the expected 2 skipped and 38
warnings. I didn't rerun the 768-test baseline or compare the warnings one by one.

## 1-million-row benchmark

Setup: 1,000,000 unique made-up rows with whole riders over 30 days, as a 26.0 MB frame with
categorical stations, using `hour_meaning: exit`. The network was built from the GTFS
fixture: 50 stations, 100 sections and 11 patterns. Each day type's matrix is 60,000 x
2,400, with about 1.23 million stored values. Each configuration ran once on this Mac.

| | First call (builds paths and 3 matrices) | Second call (cached) |
|---|---|---|
| Time, without tracing | **0.63 s** | **0.39 s** |
| Peak traced memory during the call (`tracemalloc`) | **275 MB** | **132 MB** |

In the untraced run, the whole process peaked at **441 MB RSS** over both calls, compared
with a peak of 214 MB before `assign`. Memory came from a separate traced run. Tracing
slowed its calls to 5.01 s and 4.56 s, so those aren't normal speeds. Both calls returned
72,000 rows with `unassigned` 0.0.

Extra check, also untraced: 10 million rows over 360 days took 10.30 s, then 10.68 s cached.
The process peaked at 1,134 MB RSS, compared with 1,077 MB before `assign`. Creating the
test data set most of that peak, so this doesn't show how much memory `assign` used. I
didn't investigate why 10 times the rows took more than 10 times as long.

The real network will have different patterns and path lengths, so its figures will differ.
There are no timing tests.

## Self-review

- **Separate slow calculation:** this is in the tests. It tries every route without a
  repeated station using `Fraction`, then assigns trips row by row.
  - It covers 25 random six-station networks, each with entry and exit hours.
  - It compares paths, output cells, `same_station` and `clamped`. It checks `unassigned`
    with both fractional and rounded-up whole riders.
  - It must see each of these at least 10 times: transfers, two or more transfers,
    fractional riders, section starts at exact hours, and clamping in each mode.
- **Deliberate bugs:** in a scratch copy, I made 36 one-line changes, one at a time. The
  tests failed for all 36. I chose the changes by hand, so this isn't full coverage. Each
  run stopped at its first failure. For some, that was a general test like the
  byte-for-byte one, so this doesn't show that each rule has its own test.
- **Scope:** this commit changes no existing files and creates nothing under `data/`. I
  downloaded nothing and used only made-up data.
- **Runtime:** the last focused run took 2.22 s. In the 123-test run, the slowest test took
  about 1 s (the slow calculation).
- **Size:** `network.py` is 505 lines, covering only the loading, paths and assignment that
  the brief puts in that file.

## Minor points and things to pass on

- **(Fixed in fix round 1, below.)** **Minor:** `"version": true` is accepted, because `True == 1` in Python. I left it.
- **Task 11, equal times:** schedules rounded to whole minutes could give neighbouring
  stops the same median time, so the build would exit 1. Choosing how to separate them
  needs a decision.
- **Task 11, unmapped stops:** one such stop on any trip exits 1, even if that trip doesn't
  run on a chosen date. A bus-bridge stop is one example.
- **Task 11, connections:** after building, check that every station pair connects on all
  three day types. The fixture test does this for its own network, but the builder doesn't.
- **Task 8:** `Network` doesn't expose `published_on`, `valid_from`, `valid_to` or
  `feed_sha256`, because the interface doesn't list them. `load_network` checks the dates,
  but only checks that `feed_sha256` is text. Task 8 must read them from the JSON, or the
  interface needs to change.
- **Fixture README:** `tests/fixtures/crowding/README.md` is a Task 2 file, so I didn't add
  the new made-up fixtures to it.

## Throwaway files (not in git)

I left these in place. A reboot or cleanup may remove them, including the script that made
the fixture. They're all in
`/private/tmp/claude-501/-Users-dhruvshah-transit-demand-forecasting--claude-worktrees-relaxed-knuth-1dbdbf/7799fdfc-84b3-4416-9f70-5fca2ea8944a/scratchpad/task3/`:
- `make_fixture.py`: writes the GTFS fixture and expected JSON. **Running it from the repo
  root overwrites them.**
- `bench.py`, `gtfs.zip` and `net.json`: the benchmark and its network.
- `mutate.py` and `mut/`: the deliberate-bug script and its scratch copy.

---

# Fix round 1

**Commit:** `bee8fa8` `fix(crowding): check riders against the final section table`. It's a
new commit that changes only `crowding/network.py` (now 627 lines) and
`tests/test_crowding_network.py` (now 1,121 lines). Not pushed. The 03:00 rule is unchanged.
This section replaces the earlier `unassigned` description and limits, the `version`
Minor, and the old file sizes, test counts and 1M-row figures.

## What changed

**Finding 1: `unassigned` now checks the final table**
- **Refactor first:** I moved the multiplication and the table-building into small private
  functions, `_multiply` and `_make_table`, without changing results. The tests damage what
  these return, so they fail because of the check and not because of a missing function.
- **The check:** the new `_count_unassigned` goes through each date on its own. It doesn't
  use `assign`'s summed trips (`by_day`), product or `totals`. The trip rows keep their own
  dates and are added up again for each date, but never expanded. It makes two checks:
  1. **Matrix against paths:** in every matrix row used, each section on the path must get
     exactly one hour's share. This is now checked per section instead of averaged over
     the path. The sections come from the paths, not from the weights.
  2. **Final table against trip rows and matrix:** the table in the result is read back and
     compared **cell by cell** (date, section and hour). The expected values use a separate
     matrix-vector product. This covers the multiplication, reshaping, zero-row removal and
     DataFrame building.
- **No double counting:** the first check compares the matrix with the paths. The second
  compares the table with the matrix. Riders in neither the trip rows nor `same_station`
  are counted separately. A test that clears the matrix row gives exactly 90, not 180.
- **Losses and extras never cancel:** they're added up separately, so equal changes on one
  date, or in different hours of one section, still show up. Date totals would miss those.
- **Bad table rows:** rows with an unknown date, section or hour, or that repeat an earlier
  one, count as extra. Their minus signs are ignored, so they can't cancel out. `NaN` or
  infinite riders count as 0 in their own cell, plus one extra rider-section.
- **What the number means (also in the docstring):**
  - **0:** nothing was lost or added. Correct whole-rider runs give exactly 0. Fractional
    riders can leave a tiny rounding value.
  - **Positive:** riders were lost. Any extra riders don't reduce it.
  - **Negative:** there are extra riders, and nothing was lost beyond rounding. The
    rounding allowance (1e-10 of riders) only affects the **sign**. It never turns a
    difference into 0.
  - **Units:** rider-sections become riders using each date's average path length. In the
    90-rider example, losing the second date gives 30, half the output 45, all of it 90,
    and doubling it -90. With mixed path lengths, this is an average, not a count of
    particular people. If there's no path length to use (a date with no trips or an unknown
    date), one rider-section counts as one rider.

**Limits:** this checks that riders aren't lost or added, not that everyone is routed
correctly. The expected values use the same matrix and `slot` numbering as `assign`. If the
matrix put riders in the wrong **hour** on the right section, or `slot` was wrong, the
check could still give 0. The slow reference test checks both, but only on test data.

**Finding 2: version and number checks**
- The version must have `type(...) is int`, which rejects `true` and `1.0`.
- Offsets and `transfer_minutes` must be from 0 to `MAX_MINUTES = 1440`, a whole service
  day. A comment explains why. Even a path with a thousand of each stays under 2**53 ms.
- Comparing with the limit also rejects `NaN`, infinity and `10**400` without an overflow.
  Every error is a `ValueError` that names the file.
- The tests cover `True`, `1.0`, `10**400`, `1e300` and 1440.001 (just over the limit). They
  also check that exactly 1440 loads.

## TDD evidence

Covering command, from the worktree:
`~/.venvs/tdf-py314/bin/python -m pytest -q -W error -p no:cacheprovider tests/test_crowding_network.py`
Some runs also used `--durations=3`, and I filtered the output with `tail` or `grep`. The
final run before committing put `-q` after the plugin option.

**Refactor only:** same results, all existing tests passed:
```
125 passed in 2.90s
```

**RED 1: both findings, with only the refactor in place.** This was expected: the old
`unassigned` never looked at the output, and the old loader checks had these gaps. Selected
lines:
```
E       Failed: DID NOT RAISE ValueError
E       OverflowError: int too large to convert to float
E       assert False
E           AssertionError: assert 0.0 > 0.001
E           assert 0.0 == -28144.68151415303 ± 0.0281447
E           AssertionError: assert 0.0 == -4
E       assert 0.0 == 45
42 failed, 126 passed in 5.00s
```
- **Finding 2:** 6 cases gave `DID NOT RAISE` and 2 gave `OverflowError`.
- **A mistake in one test:** "riders moved between rows" was missing brackets, so it failed
  with `ValueError: operands could not be broadcast together with shapes (8,) (2,)`. I
  fixed it. My targeted rerun used an invalid `-k` expression, so it **didn't run any
  tests**. The whole file then gave `42 failed, 126 passed in 3.76s`, but my shortened
  output didn't show why that test failed.
- **Proof it failed for the right reason:** I had already started the fix, so I rebuilt
  `4e6e1e3` plus the refactor in scratch (`red/`), not in the worktree. I ran this there:
  `~/.venvs/tdf-py314/bin/python -m pytest -q -W error -p no:cacheprovider "tests/test_crowding_network.py::test_riders_lost_from_the_final_table_are_unassigned[riders moved between rows]"`
  ```
  E       assert False
  1 failed in 0.96s
  ```
  Running the whole file there with `-l` gave `42 failed, 126 passed in 3.76s`. It showed
  `got        = 0.0` 29 times, once for each of the 14 product and 15 table cases.

**First version of the fix:**
```
6 failed, 162 passed in 1.67s
E       assert 2.7711166694643907e-13 == 0
```
This was a **bug in my code**. SciPy divides a sparse matrix by multiplying it by
`1 / HOUR_MS`, which isn't exact. I now compare whole milliseconds and only divide the
NumPy sums.

**GREEN 1:**
```
168 passed in 3.30s
```
The deliberate-bug checks then showed that no test covered the check's input side. I added
one, giving `169 passed in 3.17s`. That test was written after the code and never failed.
RED 2 replaced it.

**RED 2: found while reviewing my diff, before committing.**
- **Table:** `NaN`, infinite or cancelling extra rows could be missed.
- **Before the multiplication:** `by_day` was only compared with the trip rows by date
  total. One pair's loss could cancel another pair's extra riders on the same date. The
  expected table used the same wrong `by_day`, so it would match.
```
E       assert False
E       assert False
E       assert False
E       assert ([120.0, 30.0], 0.0) == ([60, 60, 30], 0)
4 failed, 170 passed in 4.45s
```
The last failure checks what the check is given: date totals instead of trip rows. A
deliberate bug covers the same-date swap itself (see below).
`test_riders_lost_before_the_multiplication_are_unassigned`, added at the same time,
**already passed**. It only damages the copy going into `_multiply`. It's a useful extra,
but not RED evidence.

**GREEN 2:**
```
174 passed in 4.42s
```

**After GREEN 2:**
- I replaced two `math.fsum` calls over the trip rows with `.sum()`. The rows are already
  in a fixed order, so this is just as repeatable and is exact for whole riders.
- The rounding-sign test no longer tested that rule, so I rewrote it. It then failed
  (`1 failed, 173 passed in 5.48s`, `E       assert -287051.2822182096 > 0`). The **test**
  was wrong: it dropped one copy of a row but kept the other, so nothing was lost. I fixed
  the test, not the sign rule.
```
174 passed in 3.83s
```

**Final run, on the code in `bee8fa8` just before committing:**
```
174 passed in 3.43s
```
There are 49 more test cases than before. As you allowed, I didn't rerun the full suite.

## Tests for Finding 1

- **Required output damage:** tests damage the result of `_multiply` (in entry and exit
  modes) or `_make_table`, never the matrix.
  - Both cover losing one date, half the riders or everything, doubling everything, and
    moving one date's riders onto the other.
  - One product case has more extra riders on the first date than are lost on the second.
    It still gives 30.
  - On a single date, they cover riders moved to another hour or between rows, and a
    dropped row hidden by repeating one the same size.
  - For every row of a toy result, dropping it must give a positive result and repeating it
    a negative one. This covers whole and fractional riders.
  - Others cover unknown, missing, non-finite or split rows, extra riders on dates with no
    trips, and the sign when riders are fractions.
- **Extra input and matrix tests:** these are separate. They damage the summed trips going
  into the multiplication, the trip rows given to the check, or the matrix. One matrix case
  moves share between two sections of one path, which the old average would have missed.

## Deliberate bugs, in a scratch copy

`mutate2.py` makes one change at a time to a scratch copy:
- **17 changes that break `assign`:** all 17 made `unassigned` non-zero in both entry and
  exit modes, without using any other test. They include the reviewer's three cases, a
  skipped day type, dropped small cells, shifted cells, hours or dates, a cut last row, a
  slightly wrong divisor (0.00023), riders moved between hours, and a same-date pair swap
  in `by_day`.
- **22 changes to the new check or file checks:** the tests caught 21.
  - **The one they missed:** it adds up each date's extras as a net figure. That only
    changes the extras when the same date also has a loss. A loss larger than rounding
    always decides the result, so this can't hide one. Smaller ones can affect a negative
    value slightly.
- I chose these changes by hand, so they don't prove full coverage. The last two runs only
  printed filtered results. The final one showed that change as the only one missed, with
  no missed `assign` breakages.

## 1-million-row time and memory

This uses the same setup as before: 30 days, 26 MB, exit mode and the fixture's 50-station
network. Timings vary with other work on this Mac (load average about 11 at the start). To
compare fairly, I ran old and new code alternately, five times each, with each run in a new
process. "Old" is the rebuilt `4e6e1e3` plus the refactor; "new" is `bee8fa8`.

| | Old, median (range) | **New, median (range)** |
|---|---|---|
| First call (builds paths and 3 matrices) | 0.67 s (0.57-0.70) | **0.73 s (0.64-0.81)** |
| Second call (cached) | 0.40 s (0.35-0.46) | **0.48 s (0.44-0.64)** |
| Whole-process peak RSS, both calls | 443 MB (423-448) | **490 MB (473-497)** |
| Peak traced memory, first / second call (one separate run each) | 275 / 132 MB | **307 / 198 MB** |

At the median, that's about 0.06 s (9%) slower on the first call and 0.08 s (20%) slower
once cached, with 47 MB more peak RSS. **You need to decide whether that counts as "about
the same".** An earlier instrumented run timed `_count_unassigned` at 75 ms on the first
call and 108 ms on the second. It reads the table back, checks the matrix and multiplies
once per date. The five new runs all gave `unassigned` 0.0. Tracing makes calls take about
4 s, so those times aren't normal speeds.

**Optional 10-million-row comparison** (360 days; two old and two new runs, alternating,
each in a new process):
```
old: first call: 13.66 s ; unassigned 0.0 second call: 13.54 s ; unassigned 0.0 process peak RSS 938 MB (before assign: 860 MB)
new: first call: 12.90 s ; unassigned 0.0 second call: 13.77 s ; unassigned 0.0 process peak RSS 1211 MB (before assign: 999 MB)
old: first call: 12.88 s ; unassigned 0.0 second call: 13.97 s ; unassigned 0.0 process peak RSS 1159 MB (before assign: 1089 MB)
new: first call: 13.11 s ; unassigned 0.0 second call: 13.58 s ; unassigned 0.0 process peak RSS 1086 MB (before assign: 987 MB)
```
The times show no clear difference between old and new at this size. With only two runs
each, they can't rule out a small one. Peak memory varied too much between runs to compare.

## Self-review and things to pass on

- **Scope:** this round changes only the two files above. I left the other Minor findings.
- **Builder and loader limits differ:** the builder doesn't limit `--transfer-minutes` or
  offsets to 1440, so it could write a file that `load_network` rejects with a clear error.
  I didn't change the builder because the finding was about the loader. Real BART values
  should be far below the limit.
- **Using `unassigned`:** code that checks it must look for values **other than 0**, not
  just positive ones. With fractional riders, allow a small difference in either
  direction, because extra riders give a negative value.

## More throwaway files

These are in the same `scratchpad/task3/` folder as before: `red/` (the rebuilt old code),
`mutate2.py`, `prof2.py` (step timings) and `prof.py` (an unused stub). `mut/` now has the
new code. `red/` and `mut/` aren't part of the repo.
