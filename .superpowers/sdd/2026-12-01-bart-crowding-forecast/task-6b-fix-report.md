# S12-06b fix round report (review 89be747..40bad44, rulings R59-R61)

Status: DONE

Commit: c02ff7c (`fix(crowding): replay open-day scoring and evaluation guards`), changing only
`crowding/evaluate.py` and `tests/test_crowding_evaluate.py`. It has no attribution trailer, and
nothing was pushed.

## Summary, one line per finding

- I1: replay scores the target from its own file, through `last_full_day`, with only its last day allowed in `left_out`; "waiting for data" only when the target file is missing.
- M1: earlier reports are read once right after `require_committed` and checked there; the network and data files are checked before any `History` opens.
- M2: unless `allow_dirty`, the config file must pass `require_committed`, wherever it lives.
- M3: each earlier report's `inputs.data_files` must equal this run's.
- M4: `code_identity()["dirty"]` now includes untracked `crowding/**/*.py`; `run_identity` is unchanged; the 6a test is updated.
- M5: `--workers` defaults to 4, and its help text says this is projected, not measured.
- M6: all three month loops `del` the previous month's `actual` and `peaks` together with `history`.
- M7: new test checks that a `History` is dead right after `del`, with gc disabled.
- M8: replay builds the JSON and parquet bytes before creating any file.
- M9: new test checks that failing rules 1 and 2 still writes the method file with `method: baseline`.
- R60: the config sha256 guard is as strict as before, and now runs earlier.

## Behaviour changes for the controller

- Every calendar-dated replay leaves out its own last day, even when the next month's file exists. For example, September now scores 29 days with `left_out == ["2026-09-30"]`. This follows R59, and it means Task 8 / `archive.py` is the only path to a full-month score.
- A comparison-stage `history_start` refusal can no longer be reached. `history_start` lives in the config, and the config guard runs first. The selection stage still checks `history_start` before dirty code, and a test covers that.

## Tests

- `tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider`: **130 passed** (122 before).
  - Red first: the new and changed tests gave 15 failures before the code changed. The M9 test
    passed at once, as expected, because no code path skipped writing the method file.
- Full py314 suite (`pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p
  no:cacheprovider`, run at 38% memory free): **1348 passed, 2 skipped**, 38 warnings, 80 subtests passed (was 1340).
  - The bare `pytest -q -p no:cacheprovider` stops at collection with 8 errors: the assistant and API
    tests need the py311 venv (httpx, fastapi, google). The ignores are the same ones used by the 6a
    and 6b reports.
- No worker-memory measurements were run.

## Findings

- **I1 (R59).**
  - `replay` now scores a target from its own file alone. It reads `History.until(data, the target's
    last day)`, then scores the days through `last_full_day`.
  - The new `_replay_days` (sharing `_days_through` with `scored_days`) allows only the target's own
    last day to be left out.
  - `scores` records `days_covered`, `first_day`, `last_day` (the scored range) and `left_out`.
  - "waiting for data" is written only when `trips/<target>.parquet` is missing. Any other data
    problem raises.
  - `_complete_cutoff` is gone, and no later full-month rescore was added.
  - Tests changed:
    - The waiting test is retargeted to December from the 2026-10-31 cutoff (no file), as in Task 15.
    - New: October from its own file scores 30 days with `left_out == ["2026-10-31"]`. Its totals
      equal the test stage's October exactly.
    - New: September is scored from files up to September's alone (29 days, `left_out ==
      ["2026-09-30"]`), and `trips/2026-10.parquet` is not read.
    - New: unit tests for the left-out rule.
- **M1.**
  - Each earlier report is now read once, right after its `require_committed`, and its stage, kind,
    config sha and selection link are checked there.
  - The network is loaded and checked against the earlier reports before any `History` is opened.
  - The ordering test was rewritten: unconfirmed, not tracked, a different config, report exists, a
    different network, dirty, then `Reached`. It asserts that no `History` was opened before the
    network refusal.
  - A comparison-stage `history_start` refusal can no longer be reached: `history_start` is in the
    config, and the config guard comes first. A new selection-stage test checks that `history_start`
    still comes before dirty code.
- **M2.** Unless `allow_dirty`, `run_stage` calls `require_committed` on the config file, whether it
  is inside the repository or outside it.
  - It runs next to the dirty-code check, and the error says the config must be committed.
  - The `pipeline` and `fresh` fixtures now commit their config at `configs/stage.yaml` in the stage
    repo. They commit with a pathspec, and only when the file changed.
  - New test: a config outside any repository, and a changed in-repo config, are refused unless
    `allow_dirty`. A config committed in another repository is accepted.
  - `replay` is unchanged (R60 exempts it).
- **M3.** The data files are hashed before the first `History` opens, and each earlier report's
  `inputs.data_files` must equal them (`ValueError` "data files"). New test: a committed selection
  with one changed sha is refused, with no `History` opened.
- **M4.**
  - The R57 untracked `crowding/**/*.py` check is now part of `code_identity()["dirty"]`, through a
    private `_code_state`.
  - `run_identity` keeps `tracked_changes` limited to tracked files, and its output is unchanged.
  - The 6a test now asserts that an untracked `crowding/new.py` makes the code dirty, then removes
    the file. The R57 test also checks `code_identity`.
- **M5.** `--workers` defaults to 4. Its help text says "default 4: projected, not measured; Task 11
  measures it", and the module docstring shows `[--workers 4]`. CLI tests cover the default, an
  explicit value, and the help text. `run_stage` still requires `workers`, as D6 specifies.
- **M6.** All three month loops (pass A, pass B and `_fixed`) now run `del history, actual, peaks`,
  and `_fixed` also deletes its `rows`. The Spy records live `_Actual` objects whenever a new month's
  actuals are made, and the test asserts the count is always 0.
- **M7.** New test: with `gc.disable()`, a `History` at both cutoffs, after `station_days`, `trips`
  and `_past_peaks`, is dead immediately after `del`. The Spy's count keeps its `gc.collect()`. This
  test is what guarantees that count is sound.
- **M8.** `write_report` is split into `_report_bytes` and `_write_new`. `replay` builds the JSON
  bytes and both parquet files in memory before `mkdir` or creating any file. New test: with
  `generated_at` made NaN, the replay raises `ValueError` and leaves no files, and a rerun then works.
- **M9.** New test:
  1. In a new repository, comparison runs with a station forecast 3× the actuals, so rules 1 and 2
     fail.
  2. Comparison is committed, then the test stage runs.
  3. The decision is `baseline` and rule 3 is still reported.
  4. The method file is written with `"method": "baseline"`, with all three report hashes.
- **R60.** The config sha256 guard is unchanged, as strict as before. It now just runs earlier.

## Concerns

- None blocking.
- `test_a_stage_needs_at_least_one_worker` still patches `History.until` itself, so its `fresh.opened`
  is not used. No change was needed.
