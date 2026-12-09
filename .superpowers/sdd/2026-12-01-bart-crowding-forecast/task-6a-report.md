# S12-06a report: scoring, ship rule, report guards and periods

**Status:** DONE_WITH_CONCERNS
**Commit:** 53252e4 feat(crowding): evaluation scoring, ship rule and report guards
**Files:** `crowding/evaluate.py` (new), `tests/test_crowding_evaluate.py` (new, 76 tests), `configs/crowding.yaml` (`ship_rule` block only)

## What I built (D1-D5)
- **D1/D2:** `ship_decision(comparison, test, rule=None)` returns a frozen `Decision` (method, rules, comparison WAPEs, wins and test WAPEs, as plain float, int and bool).
  - WAPEs are pooled with `math.fsum`.
  - Rules 1 and 3 use `value <= limit + 1e-12*max(1,|limit|)`. A win needs `m < b - 1e-12*max(1,|b|)`, so a tie is never a win.
  - Rule 3 is always computed.
  - It raises `ValueError` for a wrong column set, a wrong month count or a repeated month, negative or non-finite values, or a zero total actual.
  - `ship_rule: {min_improvement: 0.05, min_wins: 8, comparison_months: 12, test_months: 3}` was added to the config.
- **D3:**
  - `section_errors` builds a grid from the dates in either input × `network.operating(day_type(date))`. It left-joins both inputs onto the grid with fillna(0), so both get the same treatment and outside cells drop out of both. It adds the `day_type` and `holiday` columns (Sunday service or another federal holiday), worked out once per date.
  - `outside_share` gives each input's riders outside operating cells as a share of its total, and raises if the total is 0.
  - `station_errors` needs the same (date, station) set, with no repeats.
  - `od_errors` adds totals by (service-date month, day_type, o, d, hour) with an outer join and missing as 0. It returns month, day_type, abs_err, actual and wape, and raises if a group has no actual riders.
  - `wape`, `bias` and `month_totals` are added, plus `paired_months(model_totals, baseline_totals)`, which joins them for `ship_decision` and raises unless the months and the actuals match exactly.
  - Inputs are checked: dates have no time of day, hours are 3..26, and riders are finite and not negative. Repeated keys and missing section or station names raise `ValueError`.
- **D4:**
  - `write_report` serialises first (`sort_keys`, `indent=2`, `allow_nan=False`, final `\n`), then opens with `"xb"` and returns the sha256.
  - `require_committed` refuses a symlink or a missing file. It finds the file's own repository with `git -C <parent> rev-parse --show-toplevel` and runs `ls-files --error-unmatch` and `diff --quiet HEAD` with a path relative to that top level. It also compares `hash-object` with `HEAD:<path>`, because `diff` trusts the index and a `--skip-worktree` flag can hide a change.
  - Every `GIT_*` variable is removed from git's environment, so GIT_DIR and the others can't redirect it, and `GIT_LITERAL_PATHSPECS=1` is set. There's no shell.
  - `code_identity` uses `diff --quiet HEAD -- crowding configs/crowding.yaml` at the top level. Exit 1 means dirty, and any other non-zero exit raises `RuntimeError`.
- **D5:** `stage_months` covers selection, comparison and test only, and raises for `gap` or anything else. `ACTUALS_CUTOFF = date(2026, 10, 31)`, and a test asserts it's the last day of the configured test period. `scored_days` refuses a month that starts before `first_day`, and allows no missing day except exactly `[ACTUALS_CUTOFF]`.
- `evaluate.py` imports only `contract`, `network` and `source`, not `stations` or `sections`, so no Prophet or statsmodels at import.

## TDD evidence
**RED**: I wrote the tests before `crowding/evaluate.py` existed.
```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
tests/test_crowding_evaluate.py:20: in <module>
    from crowding.evaluate import (
E   ModuleNotFoundError: No module named 'crowding.evaluate'
=========================== short test summary info ============================
ERROR tests/test_crowding_evaluate.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.70s
```
This was expected, because the module didn't exist yet. The per-test RED evidence comes from the deliberate-mistake runs below: each mistake made at least one named test fail.

**GREEN**:
```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
76 passed in 2.52s
```
The slowest test takes 0.32 s, and the file takes about 2.5 s.

**Full suite**, with the command `~/.venvs/tdf-py314/bin/python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider`:
- before: `1218 passed, 2 skipped, 38 warnings, 80 subtests passed in 160.11s (0:02:40)`
- after: `1294 passed, 2 skipped, 38 warnings, 80 subtests passed in 140.70s (0:02:20)`

That's 76 new tests, with no new failures and no new warnings.

## Deliberate mistakes
These ran in a scratch copy (`/private/tmp/claude-501/s/197052815045/scratchpad/s6a/mut`, script `/private/tmp/claude-501/s/197052815045/scratchpad/s6a/mutate.py`), one mistake at a time, each with `-x -W error`:
```
CAUGHT  rule 1 strict < with no allowance: 1 failed, 1 passed in 0.78s  [FAILED tests/test_crowding_evaluate.py::test_exactly_five_percent_and_eight_wins_ships_stations]
CAUGHT  rule 1 allowance absolute 1e-9: 1 failed, 9 passed in 0.50s  [FAILED tests/test_crowding_evaluate.py::test_improvement_allows_only_relative_rounding[19.0000000001-False]]
CAUGHT  no rounding allowance in rules 1/3: 1 failed, 7 passed in 0.48s  [FAILED tests/test_crowding_evaluate.py::test_improvement_allows_only_relative_rounding[19.000000000001897-True]
CAUGHT  ties counted as wins (<=): 1 failed, 1 passed in 0.48s  [FAILED tests/test_crowding_evaluate.py::test_exactly_five_percent_and_eight_wins_ships_stations]
CAUGHT  win allowance absolute 1e-12: 1 failed, 6 passed in 0.47s  [FAILED tests/test_crowding_evaluate.py::test_a_month_within_rounding_of_the_baseline_is_a_tie_and_the_allowanc]
CAUGHT  win allowance too large (1e-9 relative): 1 failed, 6 passed in 0.48s  [FAILED tests/test_crowding_evaluate.py::test_a_month_within_rounding_of_the_baseline_is_a_tie_and_the_allowanc]
CAUGHT  min_wins compared with >: 1 failed, 1 passed in 0.46s  [FAILED tests/test_crowding_evaluate.py::test_exactly_five_percent_and_eight_wins_ships_stations]
CAUGHT  rule 3 skipped when rule 1 fails: 1 failed, 2 passed in 0.46s  [FAILED tests/test_crowding_evaluate.py::test_any_failed_rule_ships_the_baseline[comparison0-test0-improvement]]
CAUGHT  rule 3 strict improvement: 1 failed, 1 passed in 0.52s  [FAILED tests/test_crowding_evaluate.py::test_exactly_five_percent_and_eight_wins_ships_stations]
CAUGHT  averaging months instead of pooling: 1 failed, 12 passed in 0.79s  [FAILED tests/test_crowding_evaluate.py::test_rules_pool_totals_instead_of_averaging_months]
CAUGHT  rule ignores the argument (always config): 1 failed, 14 passed in 0.58s  [FAILED tests/test_crowding_evaluate.py::test_the_rule_comes_from_the_config_unless_given]
CAUGHT  no month count check: 1 failed, 16 passed in 0.57s  [FAILED tests/test_crowding_evaluate.py::test_ship_decision_refuses_bad_frames[comparison0-test0]]
CAUGHT  duplicate month allowed (len only): 1 failed, 19 passed in 0.57s  [FAILED tests/test_crowding_evaluate.py::test_ship_decision_refuses_bad_frames[comparison3-test3]]
CAUGHT  negative values allowed: 1 failed, 21 passed in 0.59s  [FAILED tests/test_crowding_evaluate.py::test_ship_decision_refuses_bad_frames[comparison5-test5]]
CAUGHT  zero actual total allowed in ship_decision: 1 failed, 26 passed in 0.60s  [FAILED tests/test_crowding_evaluate.py::test_ship_decision_refuses_bad_frames[comparison10-test10]]
CAUGHT  no operating-cell filter (outer join of inputs): 1 failed, 34 passed in 0.63s  [FAILED tests/test_crowding_evaluate.py::test_section_errors_scores_every_operating_cell_with_missing_as_zero]
CAUGHT  one day type for every date: 1 failed, 34 passed in 0.62s  [FAILED tests/test_crowding_evaluate.py::test_section_errors_scores_every_operating_cell_with_missing_as_zero]
CAUGHT  holiday only for Sunday service: 1 failed, 36 passed in 0.68s  [FAILED tests/test_crowding_evaluate.py::test_section_errors_day_type_and_holiday_columns]
CAUGHT  missing forecast not filled (dropna): 1 failed, 34 passed in 0.62s  [FAILED tests/test_crowding_evaluate.py::test_section_errors_scores_every_operating_cell_with_missing_as_zero]
CAUGHT  outside_share counts inside riders: 1 failed, 37 passed in 0.68s  [FAILED tests/test_crowding_evaluate.py::test_outside_share_reports_unscored_riders_for_each_input]
CAUGHT  duplicate section cells allowed: 1 failed, 38 passed in 0.68s  [FAILED tests/test_crowding_evaluate.py::test_section_inputs_are_checked[bad0]]
CAUGHT  station sets not compared: 1 failed, 45 passed in 0.74s  [FAILED tests/test_crowding_evaluate.py::test_station_errors_needs_the_same_station_days[actual0]]
CAUGHT  od month from calendar date: 1 failed, 50 passed in 0.82s  [FAILED tests/test_crowding_evaluate.py::test_od_errors_matches_a_simple_calculation]
CAUGHT  od per-day errors instead of monthly totals: 1 failed, 50 passed in 0.82s  [FAILED tests/test_crowding_evaluate.py::test_od_errors_matches_a_simple_calculation]
CAUGHT  od inner join (missing dropped): 1 failed, 50 passed in 0.73s  [FAILED tests/test_crowding_evaluate.py::test_od_errors_matches_a_simple_calculation]
CAUGHT  paired_months tolerates different actuals: 1 failed, 30 passed in 0.75s  [FAILED tests/test_crowding_evaluate.py::test_paired_months_refuses_different_actuals_or_months[base0]]
CAUGHT  write_report overwrites (w): 1 failed, 55 passed in 0.82s  [FAILED tests/test_crowding_evaluate.py::test_write_report_refuses_to_overwrite_its_report]
CAUGHT  write_report opens before serialising: 1 failed, 57 passed in 0.82s  [FAILED tests/test_crowding_evaluate.py::test_write_report_leaves_no_file_when_the_payload_is_not_json]
CAUGHT  write_report not sorted: 1 failed, 54 passed in 0.83s  [FAILED tests/test_crowding_evaluate.py::test_write_report_writes_canonical_json_and_returns_its_hash]
CAUGHT  write_report allows NaN: 1 failed, 57 passed in 0.80s  [FAILED tests/test_crowding_evaluate.py::test_write_report_leaves_no_file_when_the_payload_is_not_json]
MISSED  require_committed skips ls-files: 76 passed in 2.17s
CAUGHT  require_committed only ls-files (no diff, no hash): 1 failed, 59 passed in 0.96s  [FAILED tests/test_crowding_evaluate.py::test_require_committed_refuses_untracked_staged_and_changed_files]
CAUGHT  require_committed skips hash check: 1 failed, 60 passed in 1.27s  [FAILED tests/test_crowding_evaluate.py::test_require_committed_is_not_fooled_by_a_hidden_change]
CAUGHT  require_committed uses the cwd repo: 1 failed, 58 passed in 0.89s  [FAILED tests/test_crowding_evaluate.py::test_require_committed_accepts_a_committed_file]
CAUGHT  require_committed keeps GIT_* env: 1 failed, 61 passed in 1.53s  [FAILED tests/test_crowding_evaluate.py::test_require_committed_uses_the_repository_that_holds_the_file]
CAUGHT  require_committed follows symlinks: 1 failed, 63 passed in 1.82s  [FAILED tests/test_crowding_evaluate.py::test_require_committed_refuses_a_symlink]
CAUGHT  code_identity never dirty: 1 failed, 64 passed in 2.00s  [FAILED tests/test_crowding_evaluate.py::test_code_identity_reports_dirty_crowding_code]
CAUGHT  code_identity whole repo: 1 failed, 64 passed in 2.09s  [FAILED tests/test_crowding_evaluate.py::test_code_identity_reports_dirty_crowding_code]
CAUGHT  code_identity counts untracked (status): 1 failed, 64 passed in 2.17s  [FAILED tests/test_crowding_evaluate.py::test_code_identity_reports_dirty_crowding_code]
CAUGHT  stage_months accepts gap: 1 failed, 66 passed in 1.84s  [FAILED tests/test_crowding_evaluate.py::test_stage_months_refuses_other_stages[gap]]
CAUGHT  scored_days allows any month's open last day: 1 failed, 72 passed in 1.96s  [FAILED tests/test_crowding_evaluate.py::test_scored_days_refuses_any_other_missing_day[calendar-cutoff1-2026-0]
CAUGHT  scored_days never raises: 1 failed, 71 passed in 1.93s  [FAILED tests/test_crowding_evaluate.py::test_scored_days_refuses_any_other_missing_day[calendar-cutoff0-2026-1]
CAUGHT  scored_days no first-day check: 1 failed, 74 passed in 2.01s  [FAILED tests/test_crowding_evaluate.py::test_scored_days_refuses_any_other_missing_day[calendar-cutoff3-2026-0]
```
- **42 of 43 caught.** The one that survives is skipping `ls-files --error-unmatch`.
  - **Why it survives:** every case it catches is also caught by `diff --quiet HEAD` or the hash comparison: untracked, staged-only, and staged removal (`git rm --cached`, a test case added for this).
  - **Why it stays:** D4 requires it, and it's defence in depth.
- In an earlier run, `<` instead of `<=` in rule 1 *with* the allowance also survived. That's an equivalent mistake: the two differ only at exactly `limit + tol`. The strict form without the allowance is caught by the brief's 19-vs-20 test.

## Self-review
- **Rules:**
  - Floating-point noise can't flip a rule. The test helper `months()` asserts that the pooled WAPEs and win counts it builds are exact.
  - The allowance is relative and no larger than D2 allows: an absolute 1e-9, an absolute 1e-12 and a relative 1e-9 are each caught.
  - Ties are never wins, including ties within 1e-13.
  - WAPEs are pooled, not averaged: a test with unequal months passes when pooled but fails when averaged.
  - Rule 3 is reported after rule 1 or rule 2 fails.
- **Scoring:**
  - Outside riders can't reach the score. The grid only has operating cells, and the test asserts the exact sums 17, 19 and 14.
  - Both inputs go through the same reader and the same left join with fillna(0). A swapped-inputs test checks the symmetry.
  - The OD month comes from `service_date`. A Saturday trip at hour 25 on 10-31 stays in October.
- **Guards:**
  - `write_report` can't replace or truncate: `"xb"` is O_CREAT|O_EXCL, which also refuses a dangling symlink, and the test shows the target isn't created. The payload is serialised before the file is opened, so NaN or a `date` leaves no file.
  - `require_committed` can't be fooled by a same-named file in another repository, even with cwd, GIT_DIR or GIT_WORK_TREE pointing at the first repository. It refuses a symlink, and catches a `--skip-worktree` hidden change.

## Concerns and notes
- **For 6b: `evaluation/outputs/` is gitignored** (`.gitignore:110`, checked with `git check-ignore -v evaluation/outputs/crowding/selection.json`). D6 needs earlier reports committed, so 6b needs either `git add -f` or an ignore exception for `evaluation/outputs/crowding/`. Neither is in this story's scope, and I didn't touch `evaluation/`.
- **Real-worktree check:** from this linked worktree, `require_committed(Path('crowding/evaluate.py'))` passes, and `code_identity(Path('.'))` returns `{'commit': '53252e4...', 'dirty': False}`.
- **For 6b:** as D4 says, `code_identity` ignores **untracked** files under `crowding/`. A new untracked module that a stage imports wouldn't make the run dirty, and a test pins this behaviour. 6b may want `git status --porcelain` instead. That would need a decision change.
- If a disk error happens part-way through a write, `write_report` could leave a partial file, which would then block a rerun. I didn't add a cleanup, because it would be untested code for a rare failure. The next stage's `require_committed` would still refuse an uncommitted partial report.
- `outside_share` and `od_errors` raise `ValueError` when there are no actual riders, instead of returning NaN, because reports are strict JSON.
- **For 6b:** `section_errors` scores the dates found in either input. 6b must pass the forecast for scored days only. For example, a forecast for 2026-10-31 would otherwise be scored against 0 actuals.
- `Decision.rules` is a plain dict inside a frozen dataclass, so it can be serialised.

## Follow-up after the advisor's check (amended into 53252e4, not pushed)
- `require_committed` now turns the `ValueError` from `relative_to` into a `RuntimeError`, for example when the letter case differs on macOS. D4 allows only `RuntimeError`.
- `test_stage_months_and_their_cutoffs` now checks every month of every stage against `(pd.Period(m) - 2).end_time.date()`, a separate way of working out the cutoff.
- Reran `~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider`, which gave `76 passed in 2.78s`.
- Reran the full suite, which gave `1294 passed, 2 skipped, 38 warnings, 80 subtests passed in 130.59s (0:02:10)`.

## Fix round 1 (commit c6a055b, a new commit)
Review findings: (1) `require_committed` accepted a file reached through a symlinked parent folder into another repository; (2) `code_identity` missed `--skip-worktree` and `--assume-unchanged` edits.

**What changed** (only `crowding/evaluate.py` and `tests/test_crowding_evaluate.py`):
- **`require_committed`:**
  - It uses `Path(os.path.abspath(path))`, not `resolve()`, and finds the top level from the file's folder. It then walks up the unresolved parents until one resolves to that top level, and refuses if none does. That's the cross-repository case: no parent of `a/evaluation/outputs/selection.json` resolves to `b`'s top level.
  - It refuses if any part from the top level down, the file included, `is_symlink()`. Links above the top level, like `/tmp`, are still allowed.
  - It refuses a path with `..` in it, because abspath would collapse it without following links.
  - The git path is now relative to the unresolved top folder, so the old `relative_to` try/except is gone.
  - The content check now uses `hash-object --no-filters`.
- **`code_identity`:** `dirty` is now `diff --quiet HEAD` failing **or** `_hidden_changes(top)`. That function lists HEAD's files under `crowding` and `configs/crowding.yaml` with `ls-tree -r -z`, and counts it as dirty if any file is missing on disk or its raw-bytes `hash-object --no-filters` differs from HEAD's blob. Untracked files still don't count, as before.
- **Tests:**
  - `test_require_committed_refuses_a_symlinked_folder_inside_the_repository` covers the reviewer's cross-repository probe, a linked folder in the same repository, and `..`.
  - `test_require_committed_allows_a_symlink_above_the_repository` is new.
  - `test_code_identity_reports_dirty_crowding_code` is extended with skip-worktree and assume-unchanged edits to `crowding/model.py` and `configs/crowding.yaml`, and a skip-worktree deletion. Each case asserts that `git diff HEAD` itself sees nothing.
  - `test_guards_compare_raw_bytes_not_filtered_ones` uses `core.autocrlf=true` with CRLF on disk, so the filtered hash and `diff` both see no change.

**RED**, after adding the first two tests, before the fix:
```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
>       with pytest.raises(RuntimeError):
E       Failed: DID NOT RAISE RuntimeError
>           assert code_identity(repo) == {"commit": head, "dirty": True}, (flag, name, text)
E           AssertionError: ('--skip-worktree', 'crowding/model.py', 'x = 3
E           assert {'commit': '9...dirty': False} == {'commit': '9...'dirty': True}
FAILED tests/test_crowding_evaluate.py::test_require_committed_refuses_a_symlinked_folder_inside_the_repository
FAILED tests/test_crowding_evaluate.py::test_code_identity_reports_dirty_crowding_code
2 failed, 76 passed in 4.03s
```
This was expected:
- The symlinked-folder report was accepted, which is finding 1.
- A skip-worktree edit to `crowding/model.py` was reported clean, which is finding 2.

The raw-bytes test was added after the fix, so its RED evidence comes from deliberate mistakes instead: putting the filters back in either guard makes it fail (see below).

**GREEN:**
```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
79 passed in 3.93s
```
The real worktree still works: `require_committed(Path('crowding/evaluate.py'))` passes, and `code_identity(Path('.'))` gives `{'commit': 'c6a055b...', 'dirty': False}`.

**Deliberate mistakes:**
```
MISSED only the last part checked for a symlink: 78 passed in 3.49s []
CAUGHT no walk: resolve() then any repo: 1 failed, 77 passed in 3.48s ['FAILED tests/test_crowding_evaluate.py::test_require_committed_refuses_a_symlinked_folder_inside_the_repository']
CAUGHT no .. check: 1 failed, 77 passed in 3.52s ['FAILED tests/test_crowding_evaluate.py::test_require_committed_refuses_a_symlinked_folder_inside_the_repository']
CAUGHT refuse any symlink (blanket resolve != abspath): 1 failed, 77 passed in 3.49s ['FAILED tests/test_crowding_evaluate.py::test_require_committed_allows_a_symlink_above_the_repository']
CAUGHT no hidden-change check: 1 failed, 77 passed in 2.77s ['FAILED tests/test_crowding_evaluate.py::test_code_identity_reports_dirty_crowding_code']
CAUGHT deleted file not dirty: 1 failed, 77 passed in 3.18s ['FAILED tests/test_crowding_evaluate.py::test_code_identity_reports_dirty_crowding_code']
CAUGHT require_committed hash with filters: 1 failed, 78 passed  [test_guards_compare_raw_bytes_not_filtered_ones]
CAUGHT code_identity hash with filters: 1 failed, 78 passed  [test_guards_compare_raw_bytes_not_filtered_ones]
```
- **The surviving mistake:** checking only the last part for a symlink still passes. Within one repository, git itself refuses a path beyond a symlink, so `ls-files --error-unmatch` fails anyway. Across repositories, the walk's "no parent reaches the top level" refusal catches it. The check on every part stays as defence in depth.
- **The `/tmp` constraint:** a blanket "refuse any symlink" check is caught by the new test for a link above the repository.

## Fix round 2 (commit 11e9777, a new commit)
**Finding:** a committed symlink in repo `a` (`evaluation/outputs -> ../../b`) that points at the **top level** of repo `b` let `b`'s files count as committed. The walk broke at `folder.resolve() == top` before it tested that folder with `is_symlink()`.

**What changed** (only `crowding/evaluate.py` and `tests/test_crowding_evaluate.py`):
- `require_committed` checks every part of `Path(os.path.abspath(path))`, the file and all its parents. If a part `is_symlink()` and `git -C <the link's folder> rev-parse --show-toplevel` succeeds (using the clean git environment), it raises `RuntimeError`.
- Links outside every working tree are allowed, such as macOS `/tmp` and `/var`, or a link above the repository.
- The walk to the top level now only works out the path git should use, and the old symlink check inside it is gone.
- New test: `test_require_committed_refuses_a_link_to_another_repositorys_top_level` is the reviewer's exact case, checked for both `selection.json` and `reports/selection.json`.

**RED**, with the new test and before the fix:
```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
E           Failed: DID NOT RAISE RuntimeError
FAILED tests/test_crowding_evaluate.py::test_require_committed_refuses_a_link_to_another_repositorys_top_level
1 failed, 79 passed in 3.79s
```
This was expected, because `b`'s top-level `selection.json` was accepted through `a`'s link.

**GREEN:**
```
$ ~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_evaluate.py -q -W error -p no:cacheprovider
80 passed in 3.51s
```
- The existing tests still pass: `/tmp`, a link above the repository, `..`, a same-repository linked folder, and a file symlink.
- In the real worktree, `require_committed(Path('crowding/contract.py'))` passes.

**Deliberate mistakes:**
```
CAUGHT only check the last part of the path: 1 failed, 79 passed in 4.05s ['test_require_committed_refuses_a_link_to_another_repositorys_top_level']
MISSED check parents only, not the file itself: 80 passed in 3.62s []
CAUGHT refuse every symlink (no working-tree test): 1 failed, 79 passed in 4.77s ['test_require_committed_allows_a_symlink_above_the_repository']
CAUGHT no symlink check at all: 1 failed, 79 passed in 4.67s ['test_require_committed_refuses_a_link_to_another_repositorys_top_level']
CAUGHT no .. check: 1 failed, 79 passed in 3.78s ['test_require_committed_refuses_a_symlinked_folder_inside_the_repository']
```
- "Only check the last part of the path" is **now caught**.
- "Check parents only, not the file itself" survives. A committed file symlink, even one into another repository, still fails the raw-bytes check: `hash-object --no-filters` reads the target's bytes, but HEAD's blob is the link text. So the check on the file itself is defence in depth.
