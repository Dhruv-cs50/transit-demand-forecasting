# Task 4 report: daily station forecasts

**Status:** DONE_WITH_CONCERNS. **Commit:** `129e698` `feat(crowding): daily station forecasts` (base `ee6e5c5`),
then `495d57d` `fix(crowding): keep library text out of fit errors; public first_day`.
Review fix round 1 is `2f5dcbf`. Both fix reports are at the end. Except for Concerns, the earlier sections describe
`129e698`. Details that changed are marked.

## What I built

`crowding/stations.py` (381 lines):
- `StationSpec`, `candidates`, `StationForecast`, `FitFailed`, `forecast_stations`,
  `comparable_days` and `baseline_stations`.
- `params` holds only JSON types (lists, not tuples). A spec survives a JSON round trip,
  and changing the config later doesn't change it.
- **SARIMA:** `SARIMAX` with explicit orders. A season other than 7 raises `ValueError`.
  Exog is the Fourier pairs (365.25 days, counted from 2022-01-01) plus the two flags.
  Settings, also explained in comments:
  - `trend="n"`, with stationarity and invertibility enforced.
  - `concentrate_scale=True`: works out the variance directly. In the settings probe
    (4 fits, 2 made-up series), the log-likelihood was within 0.04 and fits took about
    1/3 to 1/2 of the time. Forecasts differed by at most 0.54%, and only for the
    `(0,1,1)` order.
  - `method="lbfgs"`, `maxiter=200` (the default is 50; probe fits took 31-45), and
    `cov_type="none"`, because only a point forecast is needed.
  - I rejected `mle_regression=False`: some fits didn't converge or changed the
    forecasts a lot.
- **Prophet:** weekly and yearly seasonality, unstandardised flags as regressors,
  `uncertainty_samples=0` and a fixed Stan seed. Each fit's temporary files are deleted.
- **Flags:** worked out once per call, for the fit and forecast days together.
- **Warnings:** (text **replaced in the fix below:** only each captured warning's type
  is kept now) Python warnings are captured with the "always" filter, so `-W error`
  can't turn one into a failure. Repeats are removed. `ResourceWarning` is left out,
  because it can appear at any time and contain file paths.
- **Convergence** comes from the fit, not from log messages. Workers can have different
  log levels from their parent, which would make `.warnings` depend on the number of
  workers. cmdstanpy's line-search message also contains a command and temp paths.
  - SARIMA uses `mle_retvals["converged"]`.
  - Prophet uses `stan_fit.converged`, plus its metadata to spot a fallback from L-BFGS
    to Newton. Stan counts hitting the iteration limit as a normal finish
    (`converged=True`), so I find that in its console file.
- **Library logs:** a filter drops messages from the current thread only and is removed
  afterwards. Levels, handlers, propagation and other threads' messages don't change.
  Prophet's other log warnings are dropped, not recorded. One example is its warning
  about less than 730 days of history. The selection windows are all longer than that.
- **Failures:** (text **replaced in the fix below:** only the station and error type are
  kept now) workers return failures as text, and the parent raises `FitFailed` for
  the first failed station in code order, with no chained exception.
- **Workers:** always started with `spawn`, so every platform and Python version works
  the same way. Workers get only the daily series and regressors, never `History`.
- **No thread limits**, because threading didn't change anything here (details below).
- **`comparable_days`** also rejects `n < 1` and any day that isn't after
  `last_full_day`. (**Replaced in the fix
  below:** it now uses `history.first_day`.) It reads the private `history._first_day`, because
  `station_days()` would add up every trip for each day, and I couldn't change Task 2.
- If `history_start` is after the last full day, `forecast_stations` raises
  `ValueError`. Otherwise every station would get 0.

`crowding/contract.py`: added `other_holidays`, which `is_other_holiday` now uses.
Before editing it, I saved the old function's results for every day from 2021-12-01 to
2029-01-31 (2,619 days, 44 holidays). One range call to the new function gives exactly
the same 44 dates. The test compares range and single-day calls.

## Files changed

`crowding/stations.py` and `tests/test_crowding_stations.py` (new);
`crowding/contract.py` and `tests/test_crowding_contract.py` (only what you allowed).

## TDD evidence

`PY=~/.venvs/tdf-py314/bin/python`

**RED 1:** `$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py`,
then the same for `tests/test_crowding_contract.py`
```
E   ImportError: cannot import name 'stations' from 'crowding' (.../crowding/__init__.py)
ERROR tests/test_crowding_stations.py
1 error in 0.65s
E   ImportError: cannot import name 'other_holidays' from 'crowding.contract' (.../crowding/contract.py)
ERROR tests/test_crowding_contract.py
1 error in 0.33s
```
Expected: neither the module nor the function existed yet. These errors stop pytest
from collecting the tests, so they don't show what each test checks. The deliberate
breaks below cover that.

**RED 2:** the first benchmark found a bug. With several workers, CPU time was counted
in later calls, because `pool.shutdown(wait=False)` made the `with` block skip its own
wait. `forecast_stations` returned while its workers were still running. I added
`multiprocessing.active_children() == []` checks, then ran
`$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py -k "four_workers or one_worker_or_several or resource"`
```
E       AssertionError: assert [<SpawnProces...6660 started>] == []
E         Left contains 4 more items, first extra item: <SpawnProcess name='SpawnProcess-1' pid=46682 parent=46660 started>
```
Expected: four workers were still running. (This output was cut short with `head`, so I
have no summary line. The `ResourceWarning` test was added at the same time. It covered
existing behaviour, so it isn't RED evidence; a deliberate break checks it below.)
After the fix, the same command with `or finite` added to `-k`:
```
13 passed, 48 deselected in 15.04s
```

**GREEN, on commit `129e698`:** the RED 1 commands again
```
.............................................................            [100%]
61 passed in 42.46s
................                                                         [100%]
16 passed in 9.81s
```
No import raised a warning under `-W error`, so I added no filters.

**Test time:** the new tests take about 52 s: 42 s for stations, plus about 9.5 s for the
required comparison of every day. That's under 60 s on this Mac, but CI may be slower.
They took about 60 s at first, so three tests now share one single-worker result for
each model type. The leakage test still does both of its own runs.

**Deliberate breaks:** I broke 27 rules in `stations.py` one at a time (restoring the
file each time) and ran the matching tests. 25 were caught. The other two:
- **`riders.sum() < 10` as the no-riders rule** wasn't caught, which was a real gap: the
  "one rider" test had hundreds of riders. It now has exactly one. I retried with a
  threshold of `< 2`, and the test failed (`1 failed, 60 deselected`).
- **Passing only `station` to `super().__init__`** changes nothing. Python also restores
  an exception's `__dict__` when unpickling, so `reason` survives.

Raw output: `mut.out` in the scratch folder below.

## Full suite

`$PY -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider`

The first run had one failure:
```
FAILED tests/test_crowding_stations.py::test_prophet_leaves_no_files_behind
1 failed, 1004 passed, 2 skipped, 38 warnings, 80 subtests passed in 101.45s (0:01:41)
```
The test assumed cmdstanpy's shared temp folder started empty, but it already held 140
files. Their paths show they're Prophet fit files, but not which test made them. Some
earlier tests in the same process run Prophet (`test_backtest_windows.py` matched my
search). The test now compares the files before and after the fit. It still fails if I
remove the cleanup (`1 failed, 60 deselected`).

The second run, on the same code I then committed:
```
1005 passed, 2 skipped, 38 warnings, 80 subtests passed in 99.45s (0:01:39)
```
That's the expected 942 plus 63 new tests (61 + 2), with the same number of warnings.
Searching the output for "crowding" found nothing.
`git diff --stat origin/main -- models evaluation` is empty. So is the diff from the
base for `source.py`, `network.py`, `machine_learning_files`, `website`, `data` and `docs`.

## Benchmark (made-up data, 8-core Mac: 4 performance and 4 efficiency cores)

- **Data:** 16 stations with riders (about 400 to 16,000 a day before the pattern and
  growth). The data has weekly, yearly and holiday patterns, growth, autocorrelated
  noise, and a few unusual days. The other 34 stations have no riders.
- **Windows:** `full` uses the dates you gave: cutoff 2026-08-31, so the fit runs from
  2022-01-01 to 2026-08-30. `mid` is in the middle of the selection period: cutoff
  2024-11-30, forecasting 2025-01.

**Seconds per fit with one worker** (wall time / 16)

| Candidate | full | mid |
|---|---|---|
| SARIMA (1,0,1), k=2 | 1.59 | 0.92 |
| SARIMA (1,0,1), k=4 | 2.64 | 1.43 |
| SARIMA (0,1,1), k=2 | 2.45 | 1.66 |
| SARIMA (0,1,1), k=4 | 4.38 | 2.87 |
| Prophet, yearly 4 | 0.20 | 0.13 |
| Prophet, yearly 8 | 0.18 | 0.11 |

**Convergence warnings:** none. No station with riders had a warning of any kind, for any
candidate, window or number of workers.

**Estimated time for all 3,600 fits (72 calls)**

| Window | 4 workers | 8 workers |
|---|---|---|
| mid (closest to selection) | **27 min** | **22 min** |
| full (longer history, so a high estimate) | 42 min | 32 min |

- **Method:** add up the wall time of the six candidates for 16 stations. Take out six
  pool start-ups, scale the rest by 50/16, add the start-ups back, and multiply by 12.
- The 4- and 8-worker timings come from a rerun on the commit, after the shutdown fix.
  The one-worker timings are from the first run. That fix doesn't affect one worker, but
  I also removed a redundant `np.errstate` between the runs. Using the same method, one
  worker would take 71 min (mid) or 114 min (full).
- Start-up, measured once with no riders, took 2.4 s with 4 workers and 2.6 s with 8.
  The first run measured 1.4 s and 2.1 s. It leaves out each worker's first Prophet
  import, so that time is scaled with the fits.
- Eight workers aren't twice as fast as four, because four cores are efficiency cores and
  some time goes on start-up. Each setting was timed once per version, and 16 stations
  don't balance the work like 50. Treat these numbers as rough, not limits. They cover
  only station fits: no data loading, hourly splits, assignment or scoring.

**Threads:**
- **SARIMA, before I chose the settings:** 12 fits (3 series, 4 candidates) with default
  threading, with Accelerate's `BLASSetThreading` set to one thread, and with the default
  again. All three gave the same forecast bytes. CPU time was about equal to wall time
  (a ratio of 0.98-1.00, with one fit at 0.87).
- **Final settings:** for each candidate and window, the hash of the forecast and
  warnings was the same with 1, 4 and 8 workers, and across the code versions before and
  after the shutdown fix. All six `mid` hashes also matched a one-worker run with
  `VECLIB_MAXIMUM_THREADS=1`, which took about the same time. That run used the version
  before the fix, and I didn't run `full` that way.
- **With several workers (commit, `mid`):** total CPU is well above one worker's 113.6 s,
  so I checked whether library threads were competing. These totals cover all six
  candidates, with each setting run once:

  | Workers | Default: wall / CPU | `VECLIB_MAXIMUM_THREADS=1`: wall / CPU |
  |---|---|---|
  | 4 | 52.3 s / 185.7 s | 48.4 s / 177.8 s |
  | 8 | 46.3 s / 272.8 s | 44.1 s / 269.4 s |

  All 12 hashes match. Limiting BLAS threads barely changes CPU time, so BLAS threads
  don't explain the extra CPU. Worker imports, the slower efficiency cores and shared
  memory are likely causes, but I didn't measure them separately. The limited runs were
  5-7% faster. The two default runs (before and after the shutdown fix: 48.8 s and
  52.3 s with 4 workers, 50.0 s and 46.3 s with 8) differ by 7-8%, so one run per setting
  doesn't show a real gain.
- So I added no thread limits.

Scripts and raw output: `bench.py`, `bench.out` (before the fix), `bench2.out` and
`bench3.out` (the commit, with default threads and one BLAS thread), `probe.py`, `probe.out`, `settings.py`, `pprobe.py`, `mutate.py` and `mut.out`.
I didn't save the output of `settings.py` or `pprobe.py`.

## Self-review

- **Leakage:** `test_changing_the_future_does_not_change_the_forecast` runs real SARIMA
  and real Prophet on three stations, and checks `.warnings` and the baseline too. It
  changes the riders on the open day (both of that day's rows, 8 AM and 1 AM) and on
  every day from October to December, and deletes some late rows. It also checks that a
  later cutoff sees changes on the open day and afterwards, so it can't pass without
  testing anything.
- **Exact matches:** all the frame comparisons use `check_exact=True`, and the repeat,
  worker and leakage tests also compare `.warnings`.
- **Output:** checked with `capfd`, which also catches what workers print. One test uses
  a new process with `-W error` and no log handlers, where Prophet is imported for the
  first time.
- **Fixed during my review:** a redundant `np.errstate`, the shutdown bug, the gap in the
  one-rider test, and the test that depended on the order of the suite.

## Concerns (updated after the fix)

**Closed:**
- `FitFailed` keeping the library's message: it now gives only the station and error type.
- The private `History._first_day`: replaced by the public `first_day`.

**Recorded by the controller, no change needed:**
1. **Linux isn't tested.** CI uses different numerical libraries, and I couldn't measure
   threading or speed there. Results may differ slightly between machines. If Task 6 or
   later runs on Linux, compare worker counts there first with the full history.
2. **A worker that crashes** raises `BrokenProcessPool`, not `FitFailed`, because the pool
   can't tell which station it was. Task 6 should treat it as a failed run, not a failed
   candidate.
3. **Two Prophet cases are tested only with fake fit results:** a failed line search and
   the fallback to Newton.
4. **CI time:** the new tests may take longer than 60 s there.
5. **Made-up data:** no warnings here doesn't mean none with real data.
6. **Scripts using several workers need `if __name__ == "__main__":`** because of `spawn`.
7. **Small date point:** with calendar-dated files, the first target day is 30-33 days
   after `last_full_day`, not 31-32. The code uses the real dates.

**New, from the fix:**
8. **Less detail for debugging.** A failed fit gives only a type such as `ValueError`, and
   different warnings of the same type become one entry. To see the full message, someone
   has to rerun that station's fit locally.
9. **Import errors aren't `FitFailed`.** If Prophet or cmdstanpy can't be imported, the
   import error is raised as it is, with its own message. With several workers, the pool
   adds the worker's traceback. I kept it this way on purpose: otherwise, a broken
   installation would look like a failed candidate. The import happens before the model
   gets the riders, so I don't expect ridership in it, but it can include file paths.

## Files left outside the repo

All in
`/private/tmp/claude-501/-Users-dhruvshah-transit-demand-forecasting--claude-worktrees-relaxed-knuth-1dbdbf/7799fdfc-84b3-4416-9f70-5fca2ea8944a/scratchpad/task4/`:
the scripts and output listed above, plus `bench/` (made-up test history), `full.out`,
`full2.out` and `full3.out` (full-suite output), `old_other_holidays.json`, `err1.txt`, and `h`,
`h1`, `h2` and `h3` (hash lists). I didn't touch `.playwright-mcp/`.

---

# Fix report: library text and `first_day` (commit `495d57d`)

## What changed

1. **`FitFailed(station, error_type)`** (`crowding/stations.py`)
   - `.error_type` replaces `.reason`. It's the original error's type name, or
     `NonFiniteForecast`. The message is always
     `station 12: the fit or forecast failed (ValueError)`, with that station and type.
     `FitFailed("EM")` on its own still works, with the type `unknown error`.
   - Workers already returned failures, and the parent already raised `FitFailed` outside
     any `except` block. Now workers return only the type name. With one worker or
     several, `__cause__` and `__context__` are `None`, and the first failed station in
     code order is reported.
   - This covers errors while fitting or predicting. Import errors are separate (concern 9).
2. **Captured warnings keep only their type**, such as `ConvergenceWarning`. Each type is
   kept once per station. `ResourceWarning` is still left out, because it can appear at any
   time.
3. **`History.first_day`** (`crowding/source.py`) is a read-only property that returns a
   `date`. `comparable_days` uses it. This is the only change to that file. The other Task
   2 change is its test.

## Could `.warnings` contain ridership or temporary paths?

**The old text could, in principle, so I now keep only the type of captured warnings.** I
searched the installed packages for warning calls. I didn't trace every call the fits make.

| Source | What I found | Now |
|---|---|---|
| Our notes (no riders, columns left out, convergence) | Fixed text, plus our own column names. The Prophet notes use the fit's results and never copy console text or paths (tested). | Unchanged |
| statsmodels | The warnings I read in the SARIMAX and state-space files use fixed text. One adds a label such as "ARMA and trend". | Type only |
| scipy | Its ill-conditioned-matrix warning is built from details of the matrix. I haven't shown that the fits reach it. | Type only |
| pandas | Some warnings include values (for example, sparse fill values, or another error's text). I haven't shown that the fits reach them. | Type only |
| Prophet and cmdstanpy | I found no direct `warnings.warn` calls. cmdstanpy **log** messages can include temp paths, but logs are dropped, not recorded. | Type only, if any |

I kept no exceptions for "safe" libraries, because an update could change their text. A
real one-iteration SARIMA fit still records both `SARIMA did not converge` and
`ConvergenceWarning`.

## Tests (3 more in stations, 1 in source)

- **Failures, with 1 and 3 workers, for SARIMA and Prophet:** workers don't see patched
  functions, so a bad setting causes a real library error containing a made-up value.
  - The value isn't in `str`, `repr`, `args`, the attributes, the formatted traceback or
    any chained error. This is checked before and after pickling.
  - To show the check means something, the test also runs the model directly and confirms
    that the library's own error does contain the value.
  - The value is in a named constant, so it isn't in the test's own traceback lines.
- **Chained errors and notes (one worker):** the fake error has a chained cause, a note,
  and the model's input data as an argument. None of them gets through.
- **Warnings (one worker):** the fake warnings contain the made-up value and a temp path.
  Only `RuntimeWarning` is kept.
- **`first_day`:** it's a `date`, it's the first stored day, and it can't be set.
- I updated the existing pickling, code-order, non-finite and convergence tests.

## RED

```
$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py -k "fit_failed or failed_fit or chained or captured or code_order or not_finite or convergence_warnings"
$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_source.py -k "first_day_is"
```
Selected lines (filtered with `grep`, with long lines cut):
```
E               AssertionError: assert 'ConvergenceWarning' in ('SARIMA did not converge', 'ConvergenceWarning: Maximum Likelihood optimization failed to converge. Check mle_retvals')
E         {'MT': ('RuntimeWarning: QZ7X7654321 in /tmp/made-up-QZ7X', 'RuntimeWarning: another QZ7X7654321')} != {'MT': ('RuntimeWarning',)}
E       AttributeError: 'FitFailed' object has no attribute 'error_type'
______ test_a_failed_fit_gives_only_the_station_and_error_type[sarima-3] _______
E               12: ValueError: invalid literal for int() with base 10: np.str_('QZ7X7654321')
E               {'station': '12', 'reason': "ValueError: invalid literal for int() with base 10: np.str_('QZ7X7654321')"}
E           eError: ('QZ7X7654321', array([6.28971557, 6.25958146, 6.24027585, 6.28226675, 6.23832463,
19 failed, 2 passed, 43 deselected in 7.28s

E       AttributeError: 'History' object has no attribute 'first_day'
FAILED tests/test_crowding_source.py::test_first_day_is_the_first_stored_day_and_is_read_only
1 failed, 159 deselected in 0.45s
```
- **Expected:** the old code kept the library's text, and `error_type` and `first_day`
  didn't exist.
- **It also showed that ridership could leak:** the `array([6.28971557, ...])` is the log
  of a station's (made-up) riders, inside `FitFailed`.
- The summary line comes from a second run of the same tests before I changed any code. My
  `head` had cut it off the first time.
- The 2 passes are the Prophet convergence tests. Prophet's notes were already fixed text.
- My first attempt to edit the tests stopped before saving anything, so its
  `17 passed, 44 deselected` came from the old tests and isn't evidence.

## GREEN

The three test files on commit `495d57d`:
```
$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py tests/test_crowding_source.py tests/test_crowding_contract.py
240 passed in 52.78s
```
That's 64 + 160 + 16 tests. I ran the same command before committing: `240 passed in 52.62s`.

Full suite, run once before committing:
```
$PY -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider
1009 passed, 2 skipped, 38 warnings, 80 subtests passed in 103.67s (0:01:43)
```
That's 1,005 + 4 new tests, with the same number of warnings. Searching the output for
"crowding" found nothing. After that run, I only changed one docstring line ("includes" to
"can include"). The three-file run above includes that change.
`git diff --stat origin/main -- models evaluation` is still empty.

**Deliberate breaks:** I made three, one at a time, and restored the file each time. I ran
them with `-k "gives_only or chained or captured"`:

| Break | Result |
|---|---|
| `raise FitFailed(...) from None` inside the `except` block | 5 failed, including the failed-fit tests with 1 and 3 workers |
| The worker raises `FitFailed` after the `except` block | 2 failed, **only with 3 workers** (`_RemoteTraceback` is the `__cause__`) |
| Keep the warning text | 1 failed |

The second break shows why the test needs several workers.

**Benchmark:** I didn't rerun it, because the fit settings didn't change. The earlier
hashes included warnings, but no station with riders had any, so this change doesn't
affect them.

---

# Review fix round 1 (commit `2f5dcbf`)

`fix(crowding): look up holidays once per baseline; use real sparse-station fits`.
Only `crowding/stations.py` and `tests/test_crowding_stations.py` changed. I left M3-M6
alone. There are no new concerns.

## Finding 1 (M1): one holiday lookup per baseline call

- The code for finding comparable days, with all its checks, is now in the private
  `_comparable_days(..., others)`. `_past_other_holidays` makes the lookup.
- `comparable_days(history, day, n, cfg)` makes one lookup per call, then calls the helper.
  `baseline_stations` makes one lookup and shares it between all its target days.
- **`comparable_days` is the same for callers.** The lookup now runs before its checks,
  which could only change an error if the lookup itself failed. For a history with no full
  days, the date range is reversed, and the lookup returns an empty set without an error.
- **Baseline results are the same.** Before editing, I saved results from the old code
  using the made-up benchmark history. They cover six target months, each with `n` of 4
  and 8, and include both the baseline rows and each day's comparable days. I also saved
  13 error messages, covering past, empty and duplicate days, bad `n`, too few comparable
  days, and a history with no full days. The new code matches exactly:
```
$PY -W error baseline_snap.py <scratch> compare
cases compared: 12 | error messages compared: 13 | differences: 0
```

**RED**, before changing the code:
```
$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py -k "looks_up_the_other_holidays_once"
E       assert [(datetime.da... 9, 29)), ...] == [(datetime.da...2026, 9, 29))]
E         Left contains 29 more items, first extra item: (datetime.date(2025, 9, 1), datetime.date(2026, 9, 29))
FAILED tests/test_crowding_stations.py::test_a_month_of_baselines_looks_up_the_other_holidays_once
1 failed, 66 deselected in 2.12s
```
Expected: the old code made 30 identical lookups for November, and the test allows one.
That matches the reviewer's count.

**GREEN:**
```
$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py -k "looks_up_the_other_holidays_once or baseline or comparable"
6 passed, 61 deselected in 1.70s
```

## Finding 2 (M2): real fits for the zero-rider tests

- **Old `:405`** now checks the shared real results for SARIMA and Prophet. All 47 stations
  with no riders must get a forecast of 0 and exactly one warning, saying there are no
  riders. The three stations with riders must not have that warning. I no longer check
  that they have no warnings at all, because real fits could warn on another platform.
- **Old `:417`** is now `test_one_rider_in_the_fit_history_is_enough_for_a_real_fit`, which
  fits both models for real:
  - MT has exactly one rider in the fit history. It must have a forecast above 0 on at
    least one day and no "no riders" warning. The test doesn't check an exact value.
  - EM's only rider is before `history_start`, so it must still get 0 and the warning.
  - Station 12 has rows with no riders, just to keep every date in the files.
- **Why the rider is on September 22:** negative forecasts become 0, so a fitted station
  could look like one that wasn't fitted. I tried four patterns first. With the old date,
  March 3, forecasts were above 0 on only 4 of 30 days for SARIMA (at most 0.0097 riders)
  and 14 of 30 for Prophet. With September 22, both were above 0 on all 30 days (at most
  0.0706 and 0.0663). This is still only checked on macOS.
- **Fakes:** neither test uses one now. The ones you approved (`:203`, `:298`, `:308`,
  `:385` and `:462`) haven't changed. The `sarimax_spy` fixture stays because the 50-fit
  test, `:203` and `:308` use it.

**Breaking the zero-rider rule on purpose.** I did this in a scratch copy of `crowding/`,
`configs/`, `machine_learning_files/` and the test file, and never edited the worktree for
it. A separate Python command from that folder confirmed that `crowding.stations` comes
from the copy:
`imports .../scratchpad/task4/copy/crowding/stations.py`.

Each time, I ran this in the copy (output filtered with `grep`):
`$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py -k "no_riders_gets_zero or one_rider_in_the_fit"`
```
== control (unchanged)
4 passed, 63 deselected in 6.78s
== break 1: riders.sum() < 2
E       AssertionError: assert np.False_
E       AssertionError: assert np.False_
FAILED tests/test_crowding_stations.py::test_one_rider_in_the_fit_history_is_enough_for_a_real_fit[sarima]
FAILED tests/test_crowding_stations.py::test_one_rider_in_the_fit_history_is_enough_for_a_real_fit[prophet]
2 failed, 2 passed, 63 deselected in 6.42s
== break 2: False
E               crowding.stations.FitFailed: station 16: the fit or forecast failed (LinAlgError)
E               assert (0 == 1)
E               crowding.stations.FitFailed: station 12: the fit or forecast failed (LinAlgError)
E           IndexError: tuple index out of range
FAILED tests/test_crowding_stations.py::test_a_station_with_no_riders_gets_zero_and_a_warning[sarima]
FAILED tests/test_crowding_stations.py::test_a_station_with_no_riders_gets_zero_and_a_warning[prophet]
FAILED tests/test_crowding_stations.py::test_one_rider_in_the_fit_history_is_enough_for_a_real_fit[sarima]
FAILED tests/test_crowding_stations.py::test_one_rider_in_the_fit_history_is_enough_for_a_real_fit[prophet]
4 failed, 63 deselected in 4.89s
```
- **Break 1** uses the rule for the one-rider station, so its forecast is all 0.
- **Break 2** never uses the rule. SARIMA then fails on a station with no riders. Prophet
  doesn't raise an error, but the "no riders" warning is missing (the `0 == 1` and
  `IndexError` lines).

## Covering tests

I ran the whole file just before committing, and changed nothing in between:
```
$PY -W error -m pytest -q -p no:cacheprovider tests/test_crowding_stations.py --durations=5
67 passed in 40.83s
```
That's 64 tests before, plus 3: one for holiday lookups, and one more each from running
the two zero-rider tests with both models. It's under the 60 s target. As you said, I
didn't run the full suite. `git diff --stat origin/main -- models evaluation` is still
empty.

**More scratch files**, in the same `scratchpad/task4/` folder: `baseline_snap.py`,
`baseline_before.pkl`, `sparse.py`, `copy/` (the scratch copy, left with break 2 in
place), and `bench/tmp*/` (made-up histories from `sparse.py`).
