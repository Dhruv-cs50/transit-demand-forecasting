# S12-06b review: 89be747..40bad44

Reviewer: code-reviewer (opus). Review only: no code changed.

Files: `crowding/evaluate.py`, `tests/test_crowding_evaluate.py`, `.gitignore`.

## What I checked

- **Tests.** `tests/test_crowding_evaluate.py -q -x -W error`: **122 passed in 52.8 s** (31% memory free).
  - I did not run the full suite, because `tests/test_crowding_stations.py:259` starts 4 workers and the limit for this review is 2.
  - The implementer's full run reported 1340 passed and 2 skipped.
- **`.gitignore`.** I ran `git check-ignore -v --no-index` on report, parquet, sub-folder, benchmark and calibration paths.
  - Only `evaluation/outputs/crowding/*.json` can be committed.
  - No nested `.gitignore` exists under `evaluation/`, and nothing under `evaluation/outputs` is tracked.
- **History lifetime (my own probe).** On the stage fixture data, with `gc.disable()`, I opened a `History`, called `station_days`, `trips` and `_past_peaks`, then ran `del`.
  - The weakref was dead immediately, for both cutoffs. `History` holds no reference cycle, so `del` frees it at once.

## The five judged choices

### 1. Config sha256 guard (`_earlier_reports`, evaluate.py:949-968)

Correct. It breaks nothing in D8 or D10.
- **D8.** The guard makes "exactly the selected settings" stronger. It also means `ship_rule` cannot change between comparison and test, because the test stage rebuilds rules 1 and 2 with the current config's `ship_rule`.
- **D10.** Not affected. `replay` doesn't compare the config with the method file, and the method file holds no config sha. That is right: Task 15 runs months later, and holidays or disruptions may have been updated by then.
- **For the controller.** Any byte change to the config file between stages is refused, including a `disruptions` entry or a comment. Task 12 Step 2 ("fix only the crash … run that stage again") still works unless the fix touches the config. That's the intended strictness, not a defect.

Two Minors are listed below: the guard runs late, and it doesn't cover a config that isn't committed.

### 2. `cfg` is the config file's path (evaluate.py:560-565)

Consistent with its callers and tests.
- The CLI passes `args.config`, a Path.
- Every test passes a path, from `write_config` or `pipeline.cfg`.
- `_read_config` parses exactly as `contract.load_config` does (`yaml.safe_load`), so the two cannot drift.
- `ship_decision(rule=None)` still uses `load_config()`, which is right for its own callers.

### 3. History count in selection (evaluate.py:837-878)

Confirmed: at most two `History` objects are open at any instant, and nothing leaks between passes.
- The actuals `History` is open for the whole stage. Each pass opens one forecast `History` per month and runs `del` at the end of each loop body.
- What carries across months and passes holds no `History`: `rows`, `chosen_rows`, `peaks` and `actual` are only DataFrames and Series.
- Because `History` has no cycles (probe above), the `del` takes effect at that moment, not at the next gc.
- Workers receive `partial(_forecast_station, inputs, spec)`, which holds no `History`.
- Test gap (Minor 7): the Spy calls `gc.collect()` before counting, so it could not detect a future cycle.

### 4. Ship-rule wiring

Matches D2 exactly.
- **Rule 1.** `_at_most(model, (1 - min_improvement) * base)`, with the allowance 1e-12·max(1, |rhs|).
- **Rule 2.** `m < b - 1e-12·max(1, |b|)` for each month, so a tie is not a win. The rule needs `wins >= min_wins`.
- **Rule 3.** `_at_most(test_model, test_base)`.
- **Decision.** `method` is "stations" only if all three hold. Rule 3 is always computed.
- **Comparison stage.** It checks there are exactly 12 months, then reports rules 1 and 2 using the same `_comparison_rules` helper.
- **Test stage.** It rebuilds the comparison frame from `comparison.json["monthly"]`. JSON floats round-trip exactly, and the config guard pins `ship_rule`. It then calls `ship_decision`, which checks 12 and 3 months.
- **Method file.** It is written whatever the decision.

### 5. No tracebacks, locals or raw rows

Holds.
- **Logging.** It logs only month strings.
- **Removal reasons.** `FitFailed.__str__` gives only the station and the error type. `NoShares.__str__` gives only the station.
- **Fit warnings.** These are note strings and warning category names only.
- **The CLI.** It catches `Exception`, prints no traceback, and shows a message only when the innermost frame is in `crowding/`. Errors inside crowding that wrap library errors (`network.py:383`, `_git`) quote paths or network-file problems, not ridership.
- **Reports.** No absolute paths, which the test checks.
- **Hand-ons.**
  - `BrokenProcessPool` and `ImportError` are re-raised as the same object.
  - Unexpected errors write nothing: `out` is created only at the end.
  - Reports are exclusive-create.
  - Each stage needs the previous one committed (`require_committed`).
  - `first_day < history_start` raises.
  - `largest_forecast` is reported.

## Findings

### Important

**I1. Replay won't score a calendar-dated month until the next month's file exists, which contradicts the plan's open-day rule and Task 15.** (evaluate.py:1071-1087, 1094-1101)
- **What the code does.** `_complete_cutoff` returns a cutoff only when `last_day_complete[month]` is True **and** `trips/<month+1>.parquet` exists. Otherwise the replay reports `"scores": null, "status": "waiting for data"`.
- **What the plan says.** The Global Constraints (plan line 18) say a month counts as complete "once all its calendar dates are present". Its last service day stays open, and "a first score leaves the open day out for both methods and shows the days covered".
- **Failure scenario.** Task 15 Step 2 runs `replay --target 2026-12 --cutoff 2026-10-31` once December's file arrives and expects it to be "scored against the December file (30 of 31 days until the last day is completed)". As built, it writes "waiting for data" until January's file arrives in early February.
- **Why it's Important.** Replay outputs are exclusive-create. The "waiting for data" report Task 15 writes into `--out` then blocks any rerun there, so the scored replay can never be written to that folder.
- **Why this isn't just D10 wording.** D10's "record the days covered" only makes sense if the days covered can be fewer than the whole month. The test stage already works this way for 2026-10-31.
- **Fix:**
  1. If the target's month file exists, open `History.until(data, last day of target)` and score `days <= last_full_day`.
  2. Record `days_covered`, `first_day`, `last_day` and `left_out`.
  3. Use "waiting for data" only when the target month's file is missing.
  4. Allow at most the last day to be left out, as `scored_days` does.
- **Scope of the fix.** The replay produces only the first score (30 of 31 days, with the open day in `left_out`). The later 31-day "completed" score comes from Task 8's scoring and `archive.py` (plan line 423), not from running the replay again. The replay must never overwrite its own output.
- **Test change.** `test_replay_waits_for_a_month_that_is_not_complete` currently uses October, whose file exists. Retarget it to a month with no file. Add a case: October with only October's file gives 30 days scored and `left_out == ["2026-10-31"]`.
- If the controller reads D10 as the implementer did, record a ruling instead. Either way, Task 15 needs one answer.

### Minor

**M1. The config and earlier-report checks run after the expensive load.** (evaluate.py:1011-1020)
- `_earlier_reports` (config sha, network sha, which selection the comparison used) runs after `History.until(ACTUALS_CUTOFF)` and `run_identity`. At full size that is about 6 s and about 870 MB.
- A changed config is refused only after that load. Nothing is written, so this is about cost, not correctness.
- The earlier reports are also read again from disk well after `require_committed` checked them. A file changed in between would be hashed in its changed form.
- **Fix:** read each earlier report's bytes once, right after `require_committed`, and check stage, kind and config sha there. Check the network sha right after `load_network`, which is cheap, before `History.until`. D6's order for its own five checks stays the same.

**M2. A config file outside the repository is not covered by the dirty check.** (evaluate.py:76, 560-565)
- `dirty` covers only the repo's `configs/crowding.yaml`.
- `--config /tmp/x.yaml` with changed settings runs with `dirty: false`. Only its sha is recorded, so the content can't be recovered.
- **Fix:** `require_committed(cfg_path)` before running, unless `allow_dirty`. Or record `config_committed: bool` in `inputs`.

**M3. No cross-stage check that the data files are the same.** (evaluate.py:949-968)
- Every stage hashes `meta.json` and every month up to 2026-10, and so reads the same set of files. Yet the comparison and test stages don't check that their `data_files` equal the earlier reports'.
- Re-processing the parquet files between stages, for example after a Task 11 fix, would score test and comparison against different actuals without any error.
- **Fix:** in `_earlier_reports`, also require `report["inputs"]["data_files"] == files`. This is cheap, and it matches the reasoning behind the config guard.

**M4. R57 went into `run_identity`, not `code_identity`.** (evaluate.py:443-454, 531-549)
- R57 names `code_identity`. It still says "Untracked files don't count", and the 6a test at test_crowding_evaluate.py:724-725 asserts that.
- Every report goes through `run_identity`, so R57 does take effect today. No other caller of `code_identity` exists in the repo or the plan.
- A future caller, such as Task 8's job identity, could pick the function that ignores untracked code.
- **Fix:** either fold `untracked_code` into `code_identity()["dirty"]` and update the 6a test, or record a ruling that `run_identity` is the R57 entry point and make `code_identity` private.

**M5. R58 is not reflected: `--workers` is required and has no default.** (evaluate.py:1225)
- R58 came after this commit.
- **Fix:** `default=4`, with help text saying 4 is projected, not measured (Task 11 measures it). Alternatively, record that the runbook passes `--workers 4`.

**M6. The previous month's actuals are still alive while the next month's load.** (evaluate.py:863, 918)
- `actual = stage.actual(month, sections=True)` runs before the old `actual` (one month of trips plus reconstructed sections) is released, so two months are in memory for a moment.
- This doesn't affect the `History` count.
- **Fix:** add `del actual` (and `peaks`) at the end of each loop body, next to `del history`.

**M7. The History-count test calls `gc.collect()` before counting.** (test_crowding_evaluate.py:950)
- A future reference cycle on `History` would pass the test but keep three histories alive in a real run.
- **Fix:** count without gc, or add a small test that a weakref to a `History` is dead right after `del` with gc disabled.

**M8. A replay can leave files behind that block a rerun.** (evaluate.py:1194-1198)
- The two parquet files are written before `write_report` builds and writes the JSON. If the JSON step fails (for example a non-finite value with `allow_nan=False`), the parquet files remain and the replay can't run again.
- **Fix:** build the JSON bytes, by serialising the payload, before creating any file. Or write the JSON first, or remove the parquet files if the JSON write fails.

**M9. No test forces the test stage to write the method file after rules 1 or 2 failed.** (D8)
- The code has no branch that could skip the write.
- **Fix:** an optional test that forces the comparison rules to fail with a fake forecast and checks that `method_out` is written with `method: baseline`.

## Verdict

**CHANGES_REQUESTED**, for I1 (replay scoring against the plan's open-day rule and Task 15). I1 needs either a fix or an explicit controller ruling. The Minors can be fixed in the same round or deferred.

Otherwise everything holds:
- the stage order and its guards;
- the ship-rule arithmetic;
- the R55, R56 and R57 behaviour;
- the History limit;
- the failure handling;
- what the reports contain.
