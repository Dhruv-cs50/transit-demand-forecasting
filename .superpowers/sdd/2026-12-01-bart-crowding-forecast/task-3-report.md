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
  - `unassigned` uses the matrix that was actually applied, averaged over **every** section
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

- **Minor:** `"version": true` is accepted, because `True == 1` in Python. I left it.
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
