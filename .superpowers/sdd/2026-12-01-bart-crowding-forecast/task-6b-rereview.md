# S12-06b scoped re-review: 40bad44..c02ff7c

Reviewer: code-reviewer (opus). Review only: no code changed.

Scope: the fix round for I1 and M1-M9 of `task-6b-review.md`, under rulings R59-R62. Nothing the first review approved is reopened.

Tests: `tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider` gave **130 passed in 68.7 s**, at 37% memory free, with HEAD at c02ff7c and a clean tree.

## Items

- **I1: FIXED.** `_replay_scores` (evaluate.py:1118) returns "waiting for data" only when `trips/<target>.parquet` is missing. Otherwise it reads `History.until(data, last day of target)` and scores through `last_full_day`.
  - `_replay_days` lets only the target's own last day be left out.
  - `scores` records `days_covered`, `first_day`, `last_day` and `left_out`.
  - R62 holds: `source.History.until` sets `last_full_day = cutoff - 1` for every calendar-dated cutoff, whatever later files exist.
  - No later month is read, because `_data_files(data, target)` stops at the target.
  - The October and September tests fail on 40bad44. Before the fix, October was "waiting" and September scored 30 days, not 29.
  - Source only writes months whose calendar dates are all present (`source.py:396-401`), so a partial target file cannot be scored as if it were whole.
- **M1: FIXED.** Each earlier report is read once, right after its `require_committed`, with the stage, kind, config sha and selection link checked there. The network and data files are then checked before `History.until`. The rewritten ordering test asserts `fresh.opened == []` at the network refusal and puts the config refusal before `FileExistsError`. Both assertions fail on the old order.
- **M2: FIXED.** Unless `allow_dirty`, `run_stage` calls `require_committed(config_path)`, wherever the file lives, and wraps the error as "the config file must be committed". The test covers three cases:
  - a config outside any repository is refused;
  - a changed in-repo config is refused;
  - a config committed in another repository is accepted.

  `Reached` is a plain `Exception`, so without the check `pytest.raises(RuntimeError)` fails. Replay is untouched, as R60 says.
- **M3: FIXED.** `_same_inputs(earlier, "data_files", files, …)` runs before any `History` opens. The test changes one sha, and asserts the `ValueError` and that `opened == []`. It fails without the check, because the run would reach `Reached`.
- **M4: FIXED.** `code_identity()["dirty"]` now includes `untracked_code` through `_code_state`, and `run_identity` output is unchanged. The 6a test and the R57 test now assert that an untracked `crowding/*.py` makes `code_identity` dirty, which fails on 40bad44. No other caller of `code_identity` exists outside the tests.
- **M5: FIXED.** `--workers` defaults to 4, with help text "projected, not measured; Task 11 measures it". The CLI tests check the default, an explicit 2, and the help text. Without the default, argparse would exit.
- **M6: FIXED.** Pass A, pass B and `_fixed` each run `del history, actual, peaks`, and `_fixed` also deletes `rows`.
  - Nothing reads those names after the `del`: `actual_outside` is taken before it.
  - The Spy counts live `_Actual` objects whenever a new month's actuals are made. With the old code that count would be 1, so the test fails without the fix.
- **M7: FIXED.** `test_a_history_is_freed_by_del_alone` checks both cutoffs with gc disabled, after `station_days`, `trips` and `_past_peaks`.
- **M8: FIXED for the scenario named.** All three files' bytes (JSON and both parquet files) are built before `mkdir` or the first file is created. The test makes `generated_at` NaN, checks that no files are left, and checks that a rerun then works. On the old order it fails, because the two parquet files would remain.
- **M9: FIXED.** With a station forecast 3× the actuals, comparison gives `improvement` and `wins` False. The test stage still writes the method file, with `method: baseline` and all three report hashes, and rule 3 is reported. It passes on old code too, as expected: M9 was a test gap, not a defect.

## New findings

No Critical or Important findings.

These were checked and hold:
- **Guard order.** D6's five checks keep their relative order: confirmed, committed, exists, `history_start`, dirty. The new config, network and data-file checks sit between them, each before any `History` opens.
- **Default config path.** It is relative to the working directory for both the read and `require_committed`, so the two agree.
- **D8.** The test stage rebuilds its decision from `comparison.json` and always writes the method file.
- **D10 / R60.** Replay still skips the config guard. R62's "always leave out the last day" holds.
- The comparison stage can no longer reach its `history_start` refusal. The controller has already accepted this.

### Minor

- **N1. The config-committed refusal (M2) comes after the expensive actuals load.** (evaluate.py:1055-1066)
  - `require_committed(config_path)` runs after `History.until(ACTUALS_CUTOFF)` and `run_identity`, next to the dirty-code check.
  - Scenario: `--config /tmp/x.yaml` without `allow_dirty` loads the actuals (about 6 s and 870 MB at full size), then refuses. Nothing is written, so this costs time but is never wrong.
  - It is not one of D6's five ordered checks, so it could move before `History.until`. The docstring line "every refusal before it is cheap" is accurate as written. Optional.
- **N2. A replay can still leave a file behind if a later write fails.** (evaluate.py:1238-1239)
  - The three `_write_new` calls run in order: stations, sections, then the report.
  - Scenario: an I/O error, or a file created at the report path between the upfront `lexists` check and the write. The parquet files already written would remain and block a rerun.
  - The JSON-failure scenario that M8 named is fixed. This narrower case was there before the fix round.
  - Fix, if wanted: on an exception, unlink the files this call created. Optional.

## Verdict

**APPROVED**
