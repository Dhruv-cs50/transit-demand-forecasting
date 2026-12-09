# S12-06b report: evaluation stages, replay, command line, worker memory

Status: DONE_WITH_CONCERNS (see the end)

## What was built

Files changed: `crowding/evaluate.py`, `tests/test_crowding_evaluate.py`, `.gitignore`. No other
module, no `configs/crowding_method.json`, no helper module (only one test file needed the fixtures).

### `crowding/evaluate.py`

- `ship_decision` now shares a private `_comparison_rules` with the comparison stage. Rules 1 and 2
  are computed by the same code in both places. Behaviour unchanged (all 6a tests pass).
- **R57.** `untracked_code(repo)` lists untracked files under `crowding/` with
  `git ls-files --others -z -- crowding` (no `--exclude-standard`, so ignored `.py` files count too)
  and returns True if any ends in `.py`. `run_identity(repo)` returns
  `{"code_commit", "dirty", "tracked_changes", "untracked_code"}`: `dirty` is
  `code_identity(...)["dirty"] or untracked_code(...)`. All four fields go into each report's
  `inputs`.
- **D6 `run_stage(stage, *, data, network, out, workers, cfg=None, repo=None, allow_dirty=False,
  method_out=Path("configs/crowding_method.json")) -> dict`** (returns the report payload).
  - `cfg` is the config **file path** (default `configs/crowding.yaml`). The bytes are read once,
    hashed for `config_sha256`, then parsed. A dict is refused with `TypeError`, because a dict has no
    file to hash.
  - `repo` defaults to this package's own repository.
  - Checks, in D6's order: `require_confirmed`; earlier reports committed (`comparison` needs
    `selection.json`; `test` needs `selection.json` **and** `comparison.json`, because it reads its
    settings from the selection report); the report (and for `test`, `method_out`) must not exist and
    `method_out`'s folder must exist; `actuals.first_day >= history_start`; not dirty unless
    `allow_dirty`. Then (extra, after D6's list) the earlier reports must be the right stage/kind, have
    the same network sha256 and the same config sha256, and the comparison report must name the
    current `selection.json`'s sha256. `workers < 1` is refused before anything else.
  - Data files: sha256 of `meta.json` and every `trips/YYYY-MM.parquet` up to 2026-10 (exactly the
    files `History.until(root, 2026-10-31)` reads), taken before the first `History` opens and again
    at the end. If they differ, the run raises and writes nothing.
- **D7 selection.** Pass A: per month, one forecast `History`; every live station candidate in
  config order; `FitFailed` (only) removes it, with its message kept as a warning. Lowest pooled
  station-day WAPE wins; ties go to the earlier candidate. Pass B: per month, one forecast `History`;
  each share candidate (`share_weeks` outer, `share_alpha` inner) splits the chosen model's rows;
  `NoShares` (only) removes it; then each baseline `n`. Lowest pooled section WAPE wins each choice.
  No candidate left at any step raises `RuntimeError` and writes nothing.
- **D8 comparison/test.** Exactly the selected settings, no search. `FitFailed` or `NoShares` here
  leaves no candidate, so it becomes `RuntimeError("... no candidate is left ...")` and nothing is
  written. Comparison: `monthly` (paired month totals), rules 1 and 2, both pooled WAPEs and wins.
  Test: `monthly`, and `decision` from `ship_decision(comparison report's monthly, test monthly,
  config ship_rule)`. The test stage then writes `method_out` with `write_report` (exclusive create,
  canonical JSON): `method, station_spec, share_weeks, share_alpha, baseline_days, network_sha256,
  code_commit, reports_sha256 {selection, comparison, test}`; the test hash is `write_report`'s return
  value. It runs and writes the file even when rules 1 or 2 failed.
- **D9 report fields.** `stage`, `kind: "evaluation"`, `generated_at` (UTC, seconds);
  `months` (month, cutoff, scored_days, first/last scored, left_out); `actuals_cutoff`;
  `inputs` (data_files, network_sha256, config_sha256, code_commit, dirty, tracked_changes,
  untracked_code); `earlier_reports` (sha256 of each earlier report); selection: `candidates`
  (stations, shares, baseline_days with their scores or removal reasons) and `chosen`; comparison and
  test: `settings`; `scores.{stations,baseline}.station_day` (pooled + by month, WAPE and bias),
  `.section` (pooled, by month, by day type, by holiday), `scores.stations.od_hour` (by month and day
  type); `outside_share.{stations,baseline,actual}` (pooled + by month); `label_match: null`;
  `warnings` (fit warnings as station-month counts, removals); `largest_forecast` (D9: for each kept
  candidate, the largest station-day forecast over that station's largest past station-day riders in
  the month's forecast `History`; stations with no past riders are skipped, and a positive forecast for
  one becomes a warning). No absolute paths are recorded.
- **R56.** Every forecast, baseline and actual is filtered to `scored_days(month, actuals)` with
  `_on_days` before `station_errors`, `section_errors` and `od_errors`; station rows are filtered
  before they are split, so 2026-10-31 is never even split.
- **History limits.** One actuals `History` (2026-10-31), opened once per stage. Each forecast
  `History` is opened once per month per pass and `del`eted before the next is opened. Actual trips are
  read with `actuals.trips(first scored day, last scored day)`, one month at a time.
- **D10 `replay(target, cutoff, *, data, network, method, out, cfg=None, repo=None)`.** `method` is
  the method file's path (or a dict). Refuses a cutoff other than `cutoff_for(target)` and a network
  sha256 other than `method["network_sha256"]` (both `ValueError`), and any existing output
  (`FileExistsError`), all before reading data. Uses the shipped method's settings (station model with
  its shares, or the baseline with its `n`). Writes `replay-<target>-stations.parquet` and
  `-sections.parquet` (exclusive create), then `replay-<target>.json` with `kind: "backtest"`, the D9
  identity fields plus `method_sha256`, a forecast summary, and `status`/`scores`. It scores only if
  every day of the target is in the data: the month file exists and, for calendar dates, the month's
  last day is complete and the next month is stored (so the last evening's trips can be read).
  Otherwise `"scores": null, "status": "waiting for data"`.
- **CLI** `python -m crowding.evaluate {selection,comparison,test,replay}` with only the plan's flags
  plus `--config`. No `--force`, no `--allow-dirty`. Errors print one line: the type, and the message
  only when the innermost traceback frame is inside `crowding/` (library messages can quote rows or
  paths). No tracebacks. `--workers` is required.

### `.gitignore` (R55)

Both `evaluation/outputs/` lines (19 and 110; git's later rule wins, so both mattered) became
`evaluation/outputs/*`, and after the last one:

```
!evaluation/outputs/crowding/
evaluation/outputs/crowding/*
!evaluation/outputs/crowding/*.json
```

`git check-ignore -v --no-index --non-matching` in this worktree (a `!` rule means "can be
committed"). The first eight paths are the existing output names found in another worktree's
`evaluation/outputs/` (this worktree has none):

```
.gitignore:110:evaluation/outputs/*	evaluation/outputs/benchmark_results.csv
.gitignore:110:evaluation/outputs/*	evaluation/outputs/chronos2_zeroshot_preds.parquet
.gitignore:110:evaluation/outputs/*	evaluation/outputs/calibration
.gitignore:110:evaluation/outputs/*	evaluation/outputs/benchmark_latex.tex
.gitignore:110:evaluation/outputs/*	evaluation/outputs/benchmark_leaderboard.csv
.gitignore:110:evaluation/outputs/*	evaluation/outputs/calibration/chronos2_zeroshot_rolling
.gitignore:110:evaluation/outputs/*	evaluation/outputs/calibration/prophet_rolling
.gitignore:110:evaluation/outputs/*	evaluation/outputs/calibration/calibrators
.gitignore:115:!evaluation/outputs/crowding/*.json	evaluation/outputs/crowding/selection.json
.gitignore:115:!evaluation/outputs/crowding/*.json	evaluation/outputs/crowding/replay-2026-12.json
.gitignore:114:evaluation/outputs/crowding/*	evaluation/outputs/crowding/replay-2026-12-stations.parquet
.gitignore:114:evaluation/outputs/crowding/*	evaluation/outputs/crowding/sub/a.json
.gitignore:110:evaluation/outputs/*	evaluation/outputs/benchmark.json
.gitignore:110:evaluation/outputs/*	evaluation/outputs/crowding.json
```

Only `evaluation/outputs/crowding/*.json` can be committed (replay JSONs too, which is harmless).
The test `test_gitignore_lets_only_crowding_reports_be_committed` checks the same with the real
`.gitignore` in a temporary repository, and the pipeline test commits each report with a plain
`git add` (no `-f`). No report from a real run was committed; there is no real data.

## Commit

`40bad44 feat(crowding): evaluation stages, replay and command line` (3 files, +1630 -21), committed
with an explicit pathspec and no attribution trailer. Not pushed.

## TDD evidence

**RED 1** (tests written first, before any implementation):

```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
    from crowding.evaluate import (
E   ImportError: cannot import name 'main' from 'crowding.evaluate' (.../crowding/evaluate.py)
=========================== short test summary info ============================
ERROR tests/test_crowding_evaluate.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 1.54s
```

Expected: `run_stage`, `replay`, `main`, `untracked_code` and `run_identity` did not exist yet.

**RED 2** (code written, `.gitignore` not yet changed):

```
$ (same command)
   1 FAILED tests/test_crowding_evaluate.py::test_gitignore_lets_only_crowding_reports_be_committed
   1 ERROR tests/test_crowding_evaluate.py::test_stages_run_in_order_and_each_writes_one_report
   ... 21 errors at setup of the `pipeline` fixture ...
1 failed, 96 passed, 21 errors in 29.71s
E   subprocess.CalledProcessError: Command '['git', ..., 'add', 'evaluation/outputs/crowding/selection.json']' returned non-zero exit status 1.
```

Expected: selection ran (twice), but git refused to add the report because the folder was ignored.
That is R55's problem, so the R55 test and every test using the committed pipeline failed.

**GREEN:**

```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
118 passed in 48.07s
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py tests/test_crowding_contract.py -q -W error -p no:cacheprovider
138 passed in 213.46s (0:03:33)
```

(After the last additions: 122 tests in `test_crowding_evaluate.py`. The 213 s run was made while
the Mac was swapping: 9.0 of 10.2 GB of swap in use, with the user's apps running. On a calmer machine
the same file took 48-53 s, and the new tests took about 45 s of that, mostly the `pipeline` fixture
at about 24 s.)

**Full suite, once before committing** (before my changes: 1298 passed, 2 skipped, 38 warnings):

```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider
1340 passed, 2 skipped, 38 warnings, 80 subtests passed in 315.54s (0:05:15)
```

So there are 42 new tests, no new failures and no new warnings.

## Tests added (`tests/test_crowding_evaluate.py`)

Made-up data: calendar-dated trips 2025-11-01..2026-10-31 between 5 stations (12, CL, EM, MT, OA)
on the small GTFS network. The other 45 stations exist with 0 riders. October 31 is open, because its
1 AM trips are dated November 1. Small config: two months per stage, `ship_rule` counts 2/2,
`min_wins` 1, two SARIMA candidates (one forced to fail with `FitFailed`), shares 2x2, baselines
{2, 4}. Reports are written into a temporary git repository with this project's `.gitignore`.

- `pipeline` (module fixture): selection, a second selection into another folder, commit,
  comparison, commit, test, all with real SARIMA fits. A `Spy` records `History.until` cutoffs,
  live `History` objects (WeakSet plus gc), `History.trips` spans, forecasts, and the dates given
  to `section_errors`, `station_errors` and `od_errors`.
- Order and committed reports: `test_stages_run_in_order_and_each_writes_one_report`,
  `test_comparison_checks_come_in_order` (unconfirmed, then uncommitted selection, then existing
  report, then data before `history_start`, then dirty code, then different network; each fixed in
  turn), `test_test_stage_needs_committed_comparison_and_no_method_file`, `test_no_stage_can_run_again`.
- Refusals: `..._refuses_dirty_code_unless_allowed[changed|untracked|ignored]`,
  `..._refuses_data_that_starts_before_history_start`, `..._refuses_an_unconfirmed_source_and_an_existing_report`,
  `test_comparison_refuses_a_different_config_from_selection`,
  `test_test_stage_refuses_a_selection_report_the_comparison_did_not_use`, `..._needs_at_least_one_worker`.
  Every refusal test asserts that nothing was forecast and no report was written.
- Months and cutoffs: `test_each_stage_reads_its_months_at_their_cutoffs` (actuals at 2026-10-31
  first, then each month's cutoff; twice for selection's two passes).
- R56: `test_the_open_last_day_of_the_test_is_never_scored` (October has 30 scored days, left_out
  is 2026-10-31, and that date never reaches any of the three scoring functions in any stage).
- History limit: `test_at_most_two_histories_are_open_and_trips_are_read_a_month_at_a_time`
  (at most 1 live when each opens, at most 2 ever, every `trips()` span under 31 days).
- Determinism: `test_two_runs_give_the_same_report_apart_from_generated_at`.
- Failures: `test_a_failed_station_candidate_is_removed_with_a_warning`,
  `test_unexpected_errors_stop_the_whole_run_and_write_nothing[BrokenProcessPool|ImportError|ValueError]`
  (raised by the second candidate after the first succeeded; the same error object is re-raised),
  `test_a_failure_in_comparison_leaves_no_candidate_and_no_report[stations|shares]`,
  `test_selection_stops_when_every_candidate_fails`.
- Choices: `test_selection_picks_the_lowest_station_day_wape_and_ties_go_to_the_earlier`,
  `test_selection_removes_share_candidates_without_shares_and_breaks_ties_in_order`,
  `test_selection_reports_each_candidate_and_its_choices`.
- Report content: `test_reports_record_their_inputs_and_every_score`,
  `test_the_decision_follows_the_ship_rule_from_both_reports`,
  `test_the_test_stage_writes_the_method_file` (fields, canonical bytes, hashes of all three reports).
- R57 and R55: `test_untracked_python_under_crowding_counts_as_dirty`,
  `test_gitignore_lets_only_crowding_reports_be_committed`.
- Replay: `test_replay_waits_for_a_month_that_is_not_complete[stations|baseline]` (kind backtest,
  three files, baseline sections equal `baseline_sections` directly),
  `test_replay_scores_a_complete_month_like_the_test_stage[stations|baseline]` (September's station-day
  and section totals equal the test report's exactly),
  `test_replay_refuses_a_wrong_cutoff_a_different_network_and_existing_files`.
- CLI: `test_the_command_line_passes_its_flags_on` (also: `--force` and `--allow-dirty` are rejected),
  `test_the_command_line_shows_no_tracebacks_or_library_messages`,
  `test_the_module_runs_from_the_command_line`.

## Deliberate mistakes (scratch copy, one at a time)

Each mistake was applied to a scratch copy of `crowding/evaluate.py` (with the tests, fixtures,
config and `.gitignore`, in its own git repository), and the evaluate tests were run with `-x`. The
clean copy passed (`119 passed`). **All 27 were caught.**

| Mistake | First failing test |
|---|---|
| baseline sections not filtered to scored days (scores 2026-10-31) | test_the_open_last_day_of_the_test_is_never_scored |
| station forecast rows not filtered | test_stages_run_in_order_... (station_errors refuses) |
| skip the committed-report check | test_comparison_checks_come_in_order |
| `except RuntimeError` in pass A (catches BrokenProcessPool) | test_unexpected_errors_...[BrokenProcessPool] |
| `except (FitFailed, ImportError)` | test_unexpected_errors_...[ImportError] |
| `except Exception` | test_a_stage_refuses_dirty_code_unless_allowed[changed] |
| keep the pass-A History alive | test_at_most_two_histories_are_open_... |
| method file allowed to exist | test_test_stage_needs_committed_comparison_and_no_method_file |
| untracked code not dirty | test_a_stage_refuses_dirty_code_unless_allowed[untracked] |
| no dirty refusal | test_comparison_checks_come_in_order |
| no first_day check | test_comparison_checks_come_in_order |
| ties go to the later candidate | test_selection_picks_..._ties_go_to_the_earlier[factors1-1] |
| no network check between stages | test_comparison_checks_come_in_order |
| no config check between stages | test_comparison_refuses_a_different_config_from_selection |
| no selection-sha check in test | test_test_stage_refuses_a_selection_report_the_comparison_did_not_use |
| replay: no cutoff check | test_replay_refuses_a_wrong_cutoff_... |
| replay: no network check | test_replay_refuses_a_wrong_cutoff_... |
| replay kind "evaluation" | test_replay_waits_for_a_month_that_is_not_complete[stations] |
| NoShares not caught | test_selection_removes_share_candidates_... |
| no require_confirmed | test_comparison_checks_come_in_order |
| meta.json not hashed | test_reports_record_their_inputs_and_every_score |
| out path written into the report | test_two_runs_give_the_same_report_apart_from_generated_at |
| replay: "complete" without the next month | test_replay_waits_for_a_month_that_is_not_complete[stations] |
| ship rule read from the default config | test_stages_run_in_order_... |
| comparison FitFailed re-raised as itself | test_a_failure_in_comparison_leaves_no_candidate_and_no_report[stations] |
| actual trips read from the first stored day | test_at_most_two_histories_..._read_a_month_at_a_time |
| CLI shows library messages | test_the_command_line_shows_no_tracebacks_or_library_messages |

Output: `/private/tmp/claude-501/s/197052815045/scratchpad/task6b/mutate_out.txt`; script:
`/private/tmp/claude-501/s/197052815045/scratchpad/task6b/mutate.py`.

## Memory measurement (D11)

### How

- Committed first (40bad44), then measured. One process at a time, never alongside the suite.
- `watch_tree.py` (`/private/tmp/claude-501/s/197052815045/scratchpad/task6b/measure/`) starts the run
  in its own session. About every 4 ms it walks the whole process tree with libproc
  `proc_listchildpids` and adds up `ri_phys_footprint` (footprint, not RSS) for the main process,
  the spawned workers, the multiprocessing resource tracker, git, and CmdStan. It stops every process
  it has seen, plus the process group, at **1000 MB total**, at level 4, when swap grows by more than
  1 GB, or after 900 s. After any stop it refuses to start again for 120 s. `leftover_processes` was 0
  after every run.
- Pressure was at level 2 almost the whole time (briefly 1), with 7-10 GB of swap in use. The user's
  apps (browser helpers, Claude, WindowServer) used about 0.7-1.2 GB each. So **the level-2 budget
  (1 GB total) applied to every run.** One deviation from the design's wording: a run that started at
  level 1 was first stopped when pressure rose to 2 (`sarima-w1` on 7 months, at 885 MB; and the
  first light run). Because every run was already capped at level 2's 1 GB, I then stopped applying
  "stop on a 1-to-2 rise" to runs capped at 1 GB or less. Level 4 and swap growth still stopped runs.
  In practice the change never decided anything: every run after it (5-month `sarima-w1`/`w2`, all
  `light-*`, both `prophet-*`) started at level 2 (`level_before: 2`), so the original level-2 rules
  applied. One light run was stopped because swap grew by 1009 MB while it used only 437 MB. The
  user's apps were being swapped, and I waited 2 minutes before trying again.
- The run is `run_stage("comparison", ...)` itself: 3 target months (2026-08, -09, -10), with a made-up
  selection report committed in a throwaway repository. Settings: SARIMA (1,0,1)(0,1,1,7) with
  fourier_k 2 (or Prophet yearly_order 4), share_weeks 4, share_alpha 1, baseline_days 2. Network: the
  small GTFS fixture, which covers all 50 stations (every pair has a path on every day type).
- Data: made-up, calendar-dated, **all 50 stations riding**, about 960-990k rows a month (realistic is
  about 830k), 2026-06..2026-10. Seven months (04..10) was too much for 1 GB: the main process alone
  reached 885 MB while loading. So the history is short (1-3 months before each cutoff), and
  `baseline_days` is 2 because June has only 3 usable Fridays. A "light" copy has 10% of the rows
  (same stations, days and station series) to measure the cost of workers, which doesn't depend on
  the number of trip rows.

### Results

| Run | Data | Workers | Peak tree | Main peak | Children peak | Time | Outcome |
|---|---|---|---|---|---|---|---|
| sarima-w1 | 7 months | 1 | 885 MB | 885 | - | 16 s | stopped: pressure rose 1 to 2 |
| **sarima-w1** | 5 months, ~970k rows/month | 1 | **940 MB** | 940 | 0 | **54.5 s** | completed |
| **sarima-w2** | same | 2 | **1001 MB** (lower bound) | 904 | not recorded (field added later) | 17 s (killed) | **stopped at the 1 GB limit** |
| light-w1 | 5 months, 10% rows | 1 | 702 MB | 702 | 4.6 | 37.9 s | completed |
| light-w2 | same | 2 | 745 MB | 718 | **301.5** | 40.7 s | completed |
| **light-w4** | same | 4 | **>= 1004 MB** (lower bound) | 534 | **>= 593.2** | not measured (killed at 12 s) | **stopped at the 1 GB limit** |
| prophet-w1 | light | 1 | 647 MB | 647 | 5.8 (CmdStan) | 56.3 s | completed |
| prophet-w2 | light | 2 | 834 MB | 585 | **378.6** | 40.8 s | completed |

Over time, the main process peaks (700-940 MB) while it loads and scores. During forecasting, when
the worker pool exists, it is about 400-550 MB. (Samples every 5 s, for example the 5-month 1-worker
run: 638, 721, 715, 398, 781, 795, 689, 411, 413, 716 MB.)

**Each worker costs about 150 MB for SARIMA** (301.5/2; and 593 MB of children for 4 workers when
it was stopped), **and about 190 MB for Prophet including its CmdStan process** (378.6/2). A CmdStan
process by itself is small: 5.8 MB peak with 1 worker. Workers are re-created for every
`forecast_stations` call (a new spawn pool each time).

### What could not be measured safely

- **D11's 4-worker run could not be done at level 2.** No 4-worker run finished, at any size, and
  neither did any 8-worker run. Evidence: 2 workers on realistic data reached 1001 MB, 4 workers on
  10% data reached 1004 MB (593 MB of it workers) within 12 s, and 4 workers alone need about
  600 MB on top of a main process of at least 400-550 MB. So 1 GB can't hold them. The 4-worker
  numbers here are lower bounds, and its time is unknown.
- **The full-length history (about 55-58 months) was not run** at all, and `baseline_sections` was
  never run at 58 months (forbidden at level 2).
- **The times are not representative.** With 1-3 months of history, a SARIMA fit takes a fraction of a
  second, so starting each new spawn pool dominates. That is why 2 SARIMA workers weren't faster
  (40.7 s vs 37.9 s). Prophet, whose fits are slower, gained: 56.3 s with 1 worker vs 40.8 s with 2.
  Real fits on about 4 years of history take much longer, so workers will matter more.
- Side finding: on a 1-3 month history, the yearly Fourier terms (SARIMA k=2) and Prophet's yearly
  seasonality extrapolate wildly (section WAPE about 1e50). That comes from the made-up short history,
  not from the stage code. On real data such a candidate would simply lose, and `largest_forecast`
  makes it visible.

### Projection to the real run, and recommendation

Measured: about 150-190 MB per worker. From 5c (measured): one `History` at 58 months takes 869 MB at
`until`. Projected, not measured: actuals plus a forecast `History` come to about 1.7 GB in the main
process while workers run, and the later `baseline_sections` is about 1.2 GB on top of a single history
(5c's estimate).

| Workers | Workers' memory (measured each) | Projected total while forecasting |
|---|---|---|
| 4 | 0.6-0.76 GB | about 2.3-2.5 GB |
| 8 | 1.2-1.5 GB | about 2.9-3.2 GB |

That covers only the forecasting phase. The **scoring and baseline phase** has no workers, but at full
size it holds the actuals `History` (about 870 MB) plus the split (dense with `share_alpha: 1`),
`reconstruct` and `baseline_sections` working set. Even with 10% of the rows the main process peaked at
about 700 MB (940 MB at realistic size), so most of that working set doesn't depend on rows. That phase
could be the real main-process peak, roughly 2 GB or more (projected, not measured). So 4 workers come
to about 2.3-2.5 GB, right at the design's 2.5 GB target: borderline. Eight would be over it.

**Recommendation: 4 workers.** This Mac has 8 GB, 4 performance and 4 efficiency cores, and is
already at level 2 with the user's apps open. Eight workers add about 0.6-0.75 GB more than four,
for a speed-up that is uncertain: only four cores are performance cores, and each call starts a new
pool. Run the real stages (Task 12) only at pressure level 1, and keep the tree watcher on them.

## Self-review

- **Leakage.** Forecasts and baselines see only the month's forecast `History` at `cutoff_for(M)`.
  `largest_forecast` uses that same `History` for "past" riders. Actuals come only from the single
  `History` at 2026-10-31 and are used only for scoring. Every forecast, baseline, split trip,
  reconstructed section and actual is filtered to `scored_days` before any scoring function. A test
  spies on all three scoring functions, and two mutations confirm it.
- **Fairness.** Both methods use the same network object, the same forecast `History` per month, the
  same scored days and the same reconstructed actuals. `paired_months` refuses any difference in the
  actual totals, and none arose.
- **Order.** Test needs both earlier reports committed, the comparison made from the current
  selection, the same network and config, and no existing `test.json` or method file. Stages can't
  overwrite (exclusive create, checked up front). Settings come only from the committed selection
  report, so there is no search after selection. One limit remains: if someone deletes an
  **uncommitted** `test.json` and the method file, the test stage can run again. Committing `test.json`
  right after the run (as the order requires for the earlier ones) makes that visible in git.
- **Failures.** Nothing is written until all computing is done and the data hashes are re-checked.
  `write_report` builds the bytes before creating the file. Remaining small windows: (a) if the method
  file write fails after `test.json` is written (the folder and existence are checked up front, so
  only a disk or permission failure would do it), the test stage cannot be rerun; (b) 6a's deferred
  minor: an OS error during `f.write` leaves a partial file.
- **Warnings.** Every crowding test runs with `-W error`. The full suite still has 38 warnings, all
  existing.

## Concerns and interpretations for the controller

1. **Selection opens each month's `History` twice**, once per pass (D7's two passes). Caching every
   month's share tables to avoid it would cost far more memory. Never more than two are open.
2. **Extra guards beyond D6** (after D6's checks, before any forecast): the earlier reports must have
   the same network sha256 **and the same config file sha256**. The test stage also needs
   `selection.json` committed, and the comparison report must name the current selection's sha256. The
   config check means no config change at all between stages, including `disruptions`.
3. **`cfg` is a config file path, not a dict** (D6 left the type open), so its sha256 can be recorded.
   A dict raises `TypeError`.
4. **Replay** accepts the method as a path or a dict, has an optional `repo` (for identity), and fits
   with 1 worker (the CLI has no `--workers`). With calendar dates, a target counts as complete only
   when the next month is also stored. "The baseline's too, if it's the method" was read as: when the
   method is `baseline`, the two parquet files hold the baseline's forecasts.
5. **Workers:** each `forecast_stations` call starts a new spawn pool (the existing `stations.py`).
   In a real selection that is up to about 72 pool starts. It's not a correctness issue.
6. **Memory:** realistic multi-worker peaks are projected, not measured (see above).
7. `--workers` is required on the CLI. `run_stage` returns the report payload.
