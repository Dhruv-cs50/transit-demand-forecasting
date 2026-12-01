# SDD ledger — plan: docs/superpowers/plans/2026-12-01-bart-crowding-forecast.md
Spec: docs/superpowers/specs/2026-12-01-bart-crowding-forecast-design.md (approved by user 2026-12-01; plan + month-end rule approved, "start part A now")
Scope now: Track A only (Tasks 1-8). Tasks 9-16 are gated (files / result shown / cost approval / preview approval).
Branch feature/bart-crowding (cut from design/bart-crowding 61d1146), session worktree relaxed-knuth-1dbdbf.
Baseline: py314 suite 595 passed, 2 skipped, 38 warnings (72 s).

## Pre-flight scan
| Pair / task | Produces vs consumes | Found |
|---|---|---|
| 1 self | tests vs functions | OK. Holiday observance unspecified -> R1 |
| 1-2 | service_slot, date_meaning | OK; calendar_date undefined for service-dated files -> R2 |
| 2 self | `.max() <= date(...)` on a pandas date column | Timestamp vs date comparison raises -> R3 |
| 2 self | trips(end=cutoff) on the open day | partial rows possible -> R4 |
| 2-4, 2-5 | last_full_day, complete_weeks, station_days | OK (fits stop at last_full_day) |
| 1-3 | hour_meaning, transfer_minutes, day_type | OK; assign derives day_type from service_date |
| 3 self | NoPath raises vs `.unassigned` count | overlap -> R5 |
| 2-3, 3-5 | trip columns in, section columns out | OK |
| 4-5 | StationForecast.rows; comparable-day rule shared | OK; one comparable-days helper in stations.py, reused by sections.py (DRY) |
| 1-6, 2-6, 5-6 | periods, 2026-10-31 read limit, wape_pct | OK; November file must be ignored by the test stage if present |
| 6-7 | label match null in 6, filled in 7 (both edit evaluate.py) | OK, serial |
| 3-7, 7-8, 7-9 | direct, operating, table JSON v1 | OK |
| 2-8, 3-8, 6-8 | MonthInfo hashes, saved network, crowding_method.json | OK |
| 8 self | forecast_id format; time_created needs the GCS bucket; three modules in one story | R6, R7, R8 |
| 8 vs Global | cloud_store.py unchanged | OK with R7 |
| 1-5 vs Global | `models/`, `evaluation/` unchanged | OK; Task 6 only adds new outputs later |

## Rulings
- Ruling R1: Sunday-service holidays use actual calendar dates, with no observed-day shift; other_holiday = USFederalHolidayCalendar observed dates minus those. — spec leaves holiday details open; Task 11 checks BART's calendar — cost: a config/code change before real results.
- Ruling R2: for service-dated files, calendar_date = service_date + 1 day when the source hour < 3. — keeps one column meaning — low cost.
- Ruling R3: date columns are normalised datetime64; public functions take and return datetime.date; tests compare columns using pd.Timestamp. — pandas 3 raises on mixed comparison; object dates are slow on millions of rows — low cost.
- Ruling R4: History.trips returns only rows with service_date <= last_full_day. end in (last_full_day, cutoff] is accepted but gives no open-day rows; end > cutoff raises LeakError. — the approved month-end rule keeps the open day out of models — low cost.
- Ruling R5: NoPath raises. `.unassigned` is the conservation remainder (input - routed - same-station) and must be 0. — spec wants nothing silently dropped — low cost.
- Ruling R6: forecast_id = `<UTC YYYYMMDDTHHMMSSZ>-<first 8 hex of the serving table's sha256>`. — unique and readable — low cost.
- Ruling R7: gcs_saved_at(bucket_name) -> SavedAt opens google-cloud-storage lazily and reads time_created; no GcsStorage private members. — cloud_store.py must not change — low cost.
- Ruling R8: Task 8 is split into two stories, 8a (archive.py + upload.py + their tests) then 8b (job.py + its tests), both from the Task 8 brief. — CLAUDE.md sizing: a story is one dispatch; Task 8 is three modules — cost: one more review. Board updated.
- Ruling R9: run tasks one at a time, including 2 and 3. The plan allows 2 and 3 in parallel; the skill doesn't allow parallel implementers, and they share this worktree's index. — cost: time.

## Progress
- Task 1: dispatched (sonnet, implementer aa7573b64f368b811), BASE 75122cb
- Task 1: implementer DONE at 8604f82 (14 new tests; 609 passed, 2 skipped, 38 warnings); review next
- Task 1 review (a5ea6f4606d1d1b52): spec OK, quality Approved. ⚠️ cross-year is_other_holiday: controller checked all 2,557 days from 2022 to 2028 against one wide-range calendar, 0 mismatches. Full-suite count: RED/GREEN is in the report; the controller gate will re-run it.
- Task 1 Minors for the final review: M1 add 2026-07-03 and 2027-12-31 tests; M2 is_other_holiday takes about 4.5 ms per call (pass on to Task 4: compute once per day, not per station); M3 `nth: 0` is accepted silently; M4 cwd-relative default path (plan-mandated); M5 weak clock-change tests (brief-mandated).
Task 1: complete (commits 75122cb..8604f82, review clean)
- Ruling R10: source_contract gets `has_header: false` (unconfirmed). Without a header, `columns` means a wrong field count or a field whose values don't match its type (such as a station code in the hour column). Bad values in the right column (NaN, negative hour, non-integer riders) are `unreadable`, and negative riders are `negative`. — file format unknown — cost: parser and config only.
- Ruling R11: write_months(trips, root, *, date_meaning) records date_meaning in root/meta.json, and History.until(root, cutoff) reads it, so the plan's two-argument call stays. Mixed meanings in one root are refused. — History needs it to find the open day — low cost.
- Ruling R12: for calendar-dated files, the last service day is complete when trips has any row dated the first of the next month. Files are checked for every date network-wide. Service-dated files are always complete. — low cost; Task 11 rechecks on real data.
- Ruling R13: normalise drops rows with service_date before history_start and puts the rider and row counts in df.attrs and the log. — the plan says leave out and count, but the signature has nowhere else for the count — low cost.
- Ruling R14: History.until raises SourceError("missing_month ...") if any month from the first stored month to the cutoff's month is missing. — a cutoff past the data would silently forecast from old data — low cost.
- Task 2: dispatched (opus), BASE 891c721
- Task 2: implementer (a9ac69090ca73b0c3) DONE_WITH_CONCERNS at 0a7ae42 (103 new tests; 712 passed, 2 skipped, 38 warnings). Handling, before review:
  - C1 (correctness): skipping `combine` silently leaves Dec 31 without its 12-3 AM trips. Ruling R15: store last_day_complete per month in meta.json. For calendar-dated roots, History.until raises SourceError("open_day ...") if any stored month before the cutoff's month isn't complete. — fails closed instead of silently undercounting — low cost. Sent back.
  - C6 (raw rows in logs): Ruling R16: SourceError never contains or chains raw field values (including wrong-field-count and missing-header errors). — the plan bans raw rows in logs, so stop them at the source — low cost. Sent back.
  - C2: Task 8b must build the monthly files in a fresh temporary root on every run (pass on).
  - C3: a plain .csv cut at a row boundary can't be detected by the parser. In a date-sorted calendar file that ends at month end, the cut affects the open last day, which is never modelled, or removes whole dates, so the month isn't written. Task 11 must check the sort order and how downloads arrive (.csv or .csv.gz). Task 8b's daily-total check is the backstop. Known limit: tell the user.
  - C4: Tasks 3 and 5 must convert the categorical station columns with .astype(str) before joining strings (pass on).
  - C5: the error-name split is accepted; the file is rejected either way.
- Task 2: pre-review fixes R15 and R16 done at 6d51d04 (143 source tests; 752 passed, 2 skipped, 38 warnings). Pass on to 8b: a failed run can make a complete month look open, and writing it again fixes that (this fails closed). Review next on 891c721..6d51d04 (opus).
- Task 2 review (a643a5690d1ad94cc): spec ❌ 1, quality Needs fixes. Important 1: a non-UTF-8 header with has_header true bypasses SourceError and exposes a raw field in UnicodeDecodeError.object. Fix round 1 sent to a9ac69090ca73b0c3, FIX_BASE 6d51d04.
  ⚠️ items: real-file format and scale -> Task 11. combine + fresh root -> 8b (already passed on). .astype(str) -> Tasks 3 and 5. Test counts -> the controller gate re-runs them.
Task 2: minor (deferred): old months stay after a replacement drops one (8b uses a fresh root)
Task 2: minor (deferred): a lost meta.json lets date meanings mix; raise "meta" if parquet files exist without it
Task 2: minor (deferred): no fsync, so power loss could reorder the flag and parquet writes
Task 2: minor (deferred): combine([]) gives pandas' generic error
Usage at this point: 5-hour 62%, weekly 25%, context 52%. Checkpoint at 85%.
- Task 2 fix round 1: implementer done at 7ed4ce2 (16 new tests, 159 source tests pass with -W error; 12 failed before the fix). It also removed pyarrow's invalid-row callback, which raised an uncatchable decode error. The report has the tests, command and output. Scoped re-review next on 6d51d04..7ed4ce2 (sonnet).
  Pass on to 8b: never log traceback locals. Pass on to Task 13: field-count errors depend on pyarrow 26.0.0's wording, so the job image must use the lock's pyarrow pin.
  Open observation: two probe runs hung when piped to `head`, after parsing had finished. The cause wasn't found and a piped run wasn't repeated after the fix. No leftover probe processes (pgrep). 8b: run the job once with piped output and check that it exits.
  Leftover made-up probe files are in the session scratch folder, not the repo. Left alone.
Task 2: fix round 1/5 (2 addressed, 0 open; commits 6d51d04..7ed4ce2; re-review a3e3c177a9b09cd93 clean)
Task 2: minor (deferred): field-count errors depend on pyarrow's wording (version pinned; tests catch a change)
Task 2: complete (commits 891c721..7ed4ce2, review clean)
- Ruling R17: network.json also stores `transfer_minutes` (builder flag, default 5). assign raises ValueError if it differs from cfg. — Network.path takes no cfg, and one network hash should fully define the assignment — low cost.
- Ruling R18: builder day types: for each type, use the date (Mon-Fri / Sat / Sun within the feed's valid dates) with the most common set of active services; ties go to the earliest. Apply calendar_dates exceptions. — the script is stdlib-only and can't read the YAML; holidays are too rare to be the most common — Task 11 checks on real data.
- Ruling R19: builder station mapping: use the parent station (or the stop itself), match its stop_code, then its stop_id without `place_`, to api_code. Unmapped stops, missing codes or frequencies.txt exit 1. — fails closed; the real GTFS IDs are unconfirmed until Task 11.
- Ruling R20: a pattern that repeats a station is invalid. `operating` covers only kept sections, but counts departures from all trips. — low cost.
- Ruling R21: `clamped` counts rider-sections moved to an edge hour. — a trip can be clamped on some of its sections — low cost.
- Ruling R22: assign uses sparse matrices instead of expanding every rider row. — a year has about 10M rows, and the benchmark assigns years of data — low cost.
- Task 3: dispatched (opus), BASE 4f74eb0
- Task 3: implementer (a5e3aab0db437efd0) DONE at 4e6e1e3 (125 new tests; 893 passed, 2 skipped, 38 warnings; 1M rows assigned in 0.4-0.6 s, 441 MB process peak). Review next on 4f74eb0..4e6e1e3 (opus).
  - Ruling R23: the extra fixture gtfs_small_network.json stays. It's the expected builder output and was made before the builder existed. — needed for the brief's byte-for-byte test — no cost.
  - Pass on to 8a/8b: Network doesn't expose published_on, valid_from/valid_to or feed_sha256, so read them from the network JSON. Pass on to Task 11: check that every pair connects on every day type (already in the plan), and check any trips that start before 03:00 in the real feed.
- CHECKPOINT 20261201T121929Z (5-hour limit at 82%, saved before the Task 3 review): branch wip/feature-bart-crowding-20261201T121929Z. Finished: Tasks 1 and 2 (reviewed). In flight: the Task 3 review. Exact next step: run the opus review of Task 3 on 4f74eb0..4e6e1e3 (the review-4f74eb0..4e6e1e3.diff package is in this folder), fix anything Critical or Important, mark S12-03 done, then dispatch Task 4.
- Task 3 review (a13d9e3ff80e81a0b): spec ❌, quality Needs fixes. Path and rider calculations: no errors found.
  - Important 1: `unassigned` is worked out from the cached matrix's row sums, not the output, so it stays 0 even if all the output is lost (network.py:490-492, 504-505; docstring 390-393). It must include the actual output, with tests that lose output after the matrix multiplication (one date, some riders, everything).
  - Spec gap (reported as Minor 1, but a partly missing requirement, so it enters the loop): load_network accepts version true and 1.0, and 10**400 raises OverflowError instead of ValueError (network.py:271-273, 361).
  - Ruling R24: approve the 03:00 handling. A trip that first departs before 03:00 moves forward 24 h as a whole, and a trip crossing 03:00 stops the build. — it keeps one trip on one service day, and changing only hours 0-2 would make its hours go backwards (26 then 3) — cost: Task 11 must check the real feed.
  - ⚠️ real-feed checks (unmapped stops in unused trips, field counts, non-increasing medians from rounded times, an empty most-common service set) and every pair on every day type -> Task 11.
  - Fix round 1 sent to a5e3aab0db437efd0, FIX_BASE 4e6e1e3. Usage at 83% of the 5-hour limit.
Task 3: minor (deferred): a day type with patterns but no `operating` entry loads as having no service (network.py:118, 339)
Task 3: minor (deferred): bad-file tests use their error text as dict keys (test_crowding_network.py:151-184)
- Exact next step: when the fix is done, check that the report has tests, command and output, run a scoped re-review from 4e6e1e3, then mark S12-03 done. Start Task 4 only when the 5-hour limit is under 85%.
- Task 3 fix round 1: implementer done at bee8fa8 (174 network tests pass with -W error). Scoped re-review next on 4e6e1e3..bee8fa8 (sonnet).
  - Ruling R25: accept the speed: 0.48 s vs 0.40 s cached for 1M rows, with no clear difference at 10M. — the check runs on every real assignment, and correctness matters more than 0.1 s — cost: a few seconds in the benchmark.
  - Pass on to Tasks 5, 6 and 8b: any non-zero `unassigned` (beyond rounding) is a failure, including negative values. Compare abs(unassigned), not `> 0`.
Task 3: minor (deferred): the builder has no 1,440-minute limit, so load_network could reject a file it wrote (fails closed)
- CHECKPOINT 2026-12-01 04:52 PST: 5-hour limit at 96% (resets 14:20 UTC / 06:20 PST), weekly 31%, context 57%. PAUSED: no agents running. A background timer restarts work just after 14:22 UTC.
- Exact next step: send the scoped re-review (sonnet, re-review-prompt.md) of Task 3 fix round 1, using review-4e6e1e3..bee8fa8.diff and the two findings above. If it's clean, log the round, mark S12-03 done on the board, then dispatch Task 4 (opus). Check usage first.
  Pass on to Task 4: compute the is_other_holiday flags once per date (about 4.5 ms per call), not once per station.
