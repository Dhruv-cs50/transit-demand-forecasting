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
- RESUMED 2026-12-01 06:22 PST from wip/feature-bart-crowding-20261201T121929Z (5-hour limit at 2%). Scoped re-review of Task 3 round 1 sent (sonnet).
Task 3: fix round 1/5 (2 addressed, 0 open; commits 4e6e1e3..bee8fa8; re-review a565561ba49be3cfb clean)
Task 3: minor (deferred): a tiny loss within the rounding allowance can make unassigned negative instead of positive (documented; never rounded to 0)
Task 3: complete (commits 4f74eb0..bee8fa8, review clean)
- Ruling R26: candidates order = SARIMA (order outer, fourier_k inner), then Prophet by yearly_order. — matches the config's tie-break order — low cost.
- Ruling R27: a station with no riders in its whole fit history gets a forecast of 0, plus a recorded warning. An exog column that never changes in training is left out of the fit and the forecast, also with a warning. — a zero-variance series can't be fitted, and a flag never seen in training has no estimate — low cost; real stations have riders.
- Ruling R28: any exception while fitting or predicting becomes FitFailed(station). It must survive pickling between worker processes. — the plan says candidates with failed fits are out — low cost.
- Ruling R29: comparable days exclude every holiday (both flags). An other_holiday target uses its normal weekday. Fewer than n comparable days raises ValueError. comparable_days(history, day, n, cfg) is public, so Task 5 can reuse it. — one shared baseline rule — low cost.
- Ruling R30: Task 4 may edit contract.py and its tests only to add other_holidays(start, end, cfg) -> set[date], which is_other_holiday reuses, and to add the M1 tests. This closes Task 1 minors M1 and M2. — a per-day lookup would add about 10 minutes to the benchmark — low cost.
- Ruling R31: prediction days must be after last_full_day (otherwise ValueError), with no duplicates. Fourier terms use a fixed epoch and 365.25 days. Prophet gets a fixed seed. — repeatable runs — low cost.
- Task 4: dispatched (opus), BASE ee6e5c5
- Task 4: implementer (ae6c118bf43d561d0) DONE_WITH_CONCERNS at 129e698 (63 new tests; 1005 passed, 2 skipped, 38 warnings; new tests about 52 s). Estimated time for 3,600 fits: 27-42 min with 4 workers, 22-32 min with 8. No convergence warnings on made-up data. Handling, before review:
  - Ruling R32 (replaces part of R28): FitFailed gives the station and the original exception's type only, with no library message and nothing in __cause__ or __context__. — my dispatch asked for the message and for no ridership values, and library text can't guarantee both. The privacy rule wins — cost: less detail when debugging; a local rerun shows it.
  - Ruling R33: add a public read-only `History.first_day` property (source.py plus a test) and use it instead of `_first_day`. — no private access across modules — low cost.
  - Pass on to Task 6: BrokenProcessPool means the whole run failed, not that a candidate failed.
  - Open: exact 1-vs-4-worker matches are untested on Linux. Check the GitHub CI result for Task 4.
- Task 4: pre-review fixes R32 and R33 done at 495d57d (240 focused tests pass with -W error; 1009 passed, 2 skipped, 38 warnings). RED showed FitFailed could contain a ridership value. Captured warnings now keep only their type. GitHub CI passed on 129e698 (Linux), including the exact 1-vs-4-worker test. CI for 495d57d is still to check.
  Review next on ee6e5c5..495d57d (opus). Usage: 5-hour 9%, weekly 33%, context 59%.
  Pass on to Tasks 6 and 8b: an import error for Prophet or cmdstanpy is raised as is and means a broken install, not a failed candidate. Don't log it with a traceback, because it may include paths.
- Task 4 review (a97f8c0ea6f17ec80): quality Approved. Spec ❌ for two small departures, with no wrong results or leaks found:
  - S1 (M1): comparable_days does the other_holidays lookup once per target day (stations.py:365, 378), not once per date.
  - S2 (M2): more tests use fake models than the two allowed exceptions. Ruling R34: tests :405 and :417 must use real fits (the zero-rider results for both models, and one real sparse-station fit). The other fakes (:203, 298, 308, 385, 462) are accepted, because they need exact inputs or a forced result that real fits can't give reliably. — each one checks our own logic, not the libraries — low cost.
  - Checked concentrate_scale=True: it's the same SARIMA model with the variance solved directly. Differences (up to 0.54%, for (0,1,1) specs) come from where the search stops. Fine.
  - ⚠️ CI for 495d57d was in progress; check it. Worker-count matches over the full history on Linux -> Task 13 parity check. The real benchmark runs on this Mac.
  - ⚠️ extreme but finite forecasts (189,046 riders/day for a station with two riders, both on the last full day): real stations aren't like that, and bad forecasts lower a candidate's score. Tasks 6 and 8b: report the largest station-day forecast compared with that station's history. 8b's network-total check stays.
  - Fix round 1 sent to ae6c118bf43d561d0, FIX_BASE 495d57d.
Task 4: minor (deferred): no test compares captured warnings across worker counts (stations tests :253)
Task 4: minor (deferred): unreachable Prophet line-search branch and its fake test case (stations.py:226-227, tests :484)
Task 4: minor (deferred): the concentrate_scale comment overstates the speed-up; say 1/3 to 1/2 of the time, and mention the forecast difference of up to 0.54% (stations.py:210-211)
Task 4: minor (deferred): misleading name `open_day` in test_crowding_stations.py:740
- Task 4 fix round 1: implementer done at 2f5dcbf (67 station tests pass with -W error). Scoped re-review next on 495d57d..2f5dcbf (sonnet).
Task 4: fix round 1/5 (2 addressed, 0 open; commits 495d57d..2f5dcbf; re-review ac275cc5084e15ebb clean). CI passed on 495d57d (Linux).
Task 4: minor (deferred): the one-rider test needs a forecast above 0 on at least one day, checked on macOS only -> check CI for 2f5dcbf
Task 4: complete (commits ee6e5c5..2f5dcbf, review clean)
- Ruling R35: stations.py gets a public comparable_days_for(history, days, n, cfg) -> dict[date, list[date]], which both baselines use (one holiday lookup per call). Task 5 may edit stations.py and its tests only for this. — DRY and the once-per-date rule — low cost.
- Ruling R36: "same network.sha256" test: perfect station totals and that day's own shares must give exactly the reconstructed actuals. Swapping in a second network must change the forecast, baseline and actuals in the same way. No function may load a network itself. — results carry no hash until Tasks 6 and 8 record it — low cost.
- Ruling R37: shares cover stations with riders since history_start. One of those with no riders in the chosen weeks raises NoShares. A station with no riders ever has no share rows, and split raises NoShares only if it's given positive riders for it. — real stations all have riders, and zero forecasts need no split — low cost.
- Ruling R38: sections.py raises UnassignedRiders if abs(unassigned) > 1e-9 * max(1, input riders). With whole riders it must be exactly 0. — the pass-on from Task 3 — low cost.
- Ruling R39: split's output has the Task 2 trip columns, with calendar_date = service_date + 1 day for hours of 24 or more, and float riders. Same-station shares are kept, and assign counts them. — low cost.
- Task 5: dispatched (opus), BASE 62ced35
- RISK R-MEM (found by the controller before Task 5): this Mac has 8 GB RAM. History.until holds every trip row up to the cutoff (about 48M for 2022-01..2026-10), concat briefly needs about twice that, and `combine` checks for duplicates across all years at once. Task 5 measures a made-up year of 10M rows. If projected peaks for the full data go over about 4 GB, add a story before Task 6 to reduce History's memory use and process the years separately in combine/write_months. The public interface and leak rules stay the same. Don't leave this until Task 11.
- Task 5: implementer (aab3f23dc8eaec9c4) DONE_WITH_CONCERNS at d5f92d9 (102 new tests; 1114 passed, 2 skipped, 38 warnings; 38/38 deliberate mistakes caught). Review next on 62ced35..d5f92d9 (opus).
  - R-MEM confirmed (estimates for 48M rows, scaled up from smaller runs): combine about 8-9 GB; History.until + station_days about 5.4 GB; + baseline_sections about 4.7 GB; + shares about 4.2 GB; History.until alone about 3.8 GB; normalise under 4 GB (1.85 GB measured for one 10M-row file). The Mac also had about 9.4 of 10 GB of swap in use. A memory story goes before Task 6, after Task 5's review.
  - Ruling R40: accept shares' extra ValueError when its weeks start before history_start. — without it, shares would use data the design leaves out — no cost.
  - shares rereads the history on each call (about 10 s at 48M rows, unmeasured; about 12 min for 72 calls). Cover this in the memory story.
- Task 5 review (a3f5516accc69475b): spec ✅, quality Approved. No Critical or Important findings.
  - ⚠️ NoPath risk from alpha or fallback shares on the real network: covered by Task 11, which must already find a connected path for every pair of different stations on every day type (or stop). Not a gap.
  - ⚠️ history_start fairness: pass on to Tasks 6 and 8b. Raise an error if history.first_day is before history_start; otherwise only the baselines could use the earlier days.
  - ⚠️ reported runs: the controller gate re-runs them at the end of the sprint.
Task 5: minor (deferred): split skips the total check for share rows with a missing or unknown day_type (sections.py:212, 219-221)
Task 5: minor (deferred): a huge finite alpha (1e308) overflows and gives an empty shares table (sections.py:94, 110-111)
Task 5: minor (deferred): split's documented sort order isn't tested across origins (test_crowding_sections.py:360-384)
Task 5: complete (commits 62ced35..d5f92d9, review clean). CI passed on 62ced35 (Linux), including the one-rider test.
- Ruling R41: add story S12-05b, a memory fix before Task 6, because of R-MEM. The architect (a6b92cba9a0b9553e) is designing it now. — the full data wouldn't fit on this 8 GB Mac — cost: one or two more stories before Task 6, about a day at most.
- S12-05b design (a6b92cba9a0b9553e) is approved and saved in memory-design.md. Estimated peaks at 48M rows: writing about 1.9-2.4 GB; History steps 0.7-1.3 GB (neither measured at full size). Split into two stories, done in order: S12-05b (writing), then S12-05c (History).
- Ruling R42: use the architect's picks: temporary monthly files for writing, and packed months in memory for History. — it's the smallest change, keeps History's no-path leak rule exactly, and doesn't need a hash check on every read — cost: History grows about 60-70 MB a year.
- Ruling R43: rules for measuring at pressure level 2 are in memory-design.md. This Mac was at level 2 earlier, so waiting only for level 1 could block measuring indefinitely. — keep the user's Mac safe without stalling — cost: some large runs may stay unmeasured until there's free memory.
- Pass on to Task 6: keep at most two History objects across all processes (forecast and actuals); read actuals month by month; never call trips() over the whole history; measure main + worker memory, including CmdStan, and choose 4 or 8 workers from that (architect's estimate with History and shares: about 29-41 min with 8, 34-51 min with 4).
- Pass on to Tasks 8b, 11 and 12: use combine_and_write, never `combine`, on the full data. Pass on to Task 13: in Cloud Run, temporary files may use memory, so measure them.
- S12-05b: dispatched (opus), BASE 4f17969
- S12-05b: implementer (a4d12b0e8e070a7d3) DONE_WITH_CONCERNS at af1f66c (87 new tests; 1201 passed, 2 skipped, 38 warnings; old functions identical in 138/138 cases; combine_and_write in 136, and in the other 2 only the old path creates root). Review next on 4f17969..af1f66c (opus).
  - Measured: writing only, 48.18M rows: 638 MB peak, nearly flat (was an estimated 8-9 GB), with 59.6 MB of temporary disk. Largest completed run: 866 MB (3 real-path files, 9.09M rows). The full real path (normalise + write) wasn't measured: estimated 1.9-2.5 GB, mostly normalise (1.85 GB per 10M-row file). The 2.5 GB target isn't confirmed.
  - Ruling R44: don't change normalise now. Task 11 runs the first real yearly file alone under the watcher, before any others. If its footprint goes over 2.3 GB, add a story to reduce normalise's memory use first (ideas are in the architect's notes). — the writing problem is fixed, and real file sizes are unknown — cost: maybe a short delay in Task 11.
  - Ruling R45: accept the rider-text differences (ArrowInvalid, sometimes quoting a raw value), because normalise can't produce that input. Log the raw-value text as a deferred minor. — unreachable from real files — low cost.
  - Measuring incident (agent's own report): after a pressure stop (level 1 to 2), a loop started a 508 MB run. No harm: swap didn't grow and the level stayed at 2. The watcher now enforces a 2-minute wait. Tell the user.
Task 5b: minor (deferred): pyarrow errors for non-numeric riders (can't come from normalise) can include raw values, in the old and new paths
Task 5b: minor (deferred): SIGKILL can leave private temporary files behind (inside root only if the system temp folder is)
- S12-05b review (a39d58ea40697fe7c): spec ❌ 1 (plan-mandated), quality Needs fixes. No differences found for normalise output. Crash safety, checks and freeing are OK.
  - Important 1 (plan-mandated): "any input" isn't met for object-type riders (None, mixed numbers, Decimal), missing hours, or hours >= 32.
  - Ruling R46: limit the promise to `normalise` output (and tables with the same types and valid hours). Fix the docstring (449), the comment (478), memory-design.md and the report; don't change the logic. — normalise makes riders int64 and hours 3-26, and real files go through it. Extra checks would add memory use or change results — cost: none for real data; a future caller that skips normalise is warned by the docstring.
  - Leftover folders in the system temp folder (3, with one 8 KB file of made-up data each): the implementer must confirm they're theirs, then delete them by exact path.
  - Fix round 1 sent to a4d12b0e8e070a7d3, FIX_BASE af1f66c.
Task 5b: minor (deferred): three tests don't use temp_folder (843, 884, 982)
Task 5b: minor (deferred): rmtree(ignore_errors=True) hides real deletion failures (source.py:488)
Task 5b: minor (deferred): the impossible-year test matches only "Timestamps" (897)
Task 5b: minor (deferred): add a docstring note that temporary files could be inside root if the system temp folder is (460)
- S12-05b fix round 1: implementer done at 854d01f (docs only; 247 source tests pass; the 3 leftover folders were confirmed as its own and deleted). Scoped re-review next on af1f66c..854d01f (sonnet).
Task 5b: fix round 1/5 (1 addressed, 0 open; commits af1f66c..854d01f; re-review a4d2644eb4cebd790 clean). CI passed on af1f66c.
Task 5b: complete (commits 4f17969..854d01f, review clean). The unlimited promise in source.py:7's header goes to 5c, which edits that file.
- S12-05c: dispatched (opus), BASE f63fdcc
- 2026-12-08 18:07 PST: the S12-05c implementer (ab95aae9dca7432b0) stopped when the earlier session ended. It left no commits, working-tree changes or report. Restart S12-05c from scratch with the same dispatch, from BASE f63fdcc. Part A is handed off to its own session, because the user moved this one to course assignments.
- Next steps: S12-05c (memory-design.md "S12-05c"), review, then Tasks 6, 7, 8a, 8b, then the final branch review. Gated work (Tasks 9-16) stays gated.
- RESUMED 2026-12-08 18:10 PST in the handed-off session (worktree ecstatic-fermat-86a2eb, branch claude/ecstatic-fermat-86a2eb at f63fdcc = origin/feature/bart-crowding). The log was restored from wip 9f04cad. Commits are pushed with `git push origin HEAD:feature/bart-crowding`; the old worktree still has that branch checked out. S12-05b's root58 data is gone, so 5c rebuilds it with combine_and_write. Pressure is at level 2, with swap at 5.8/6.1 GB.
- S12-05c: re-dispatched (opus), BASE f63fdcc
- 2026-12-08 PARENT REQUEST (local_0d97a056..., "Review transit demand forecasting project"): no "Co-Authored-By" lines in any commit from now on, by the controller or by implementers. The user wants Claude credited in the README and final record instead. Told the running 5c implementer (abd644bc1114a6945). Every later dispatch must say so.
  The parent will rewrite history to remove those lines (commit messages only). Our branches (feature/bart-crowding, claude/ecstatic-fermat-86a2eb, wip/feature-bart-crowding-*) are rewritten only after we report a safe stopping point. Until then: never force-push, and never merge or rebase from main or origin/main. When we stop, SendMessage the parent saying there's no work in flight.
- S12-05c: implementer (abd644bc1114a6945) DONE_WITH_CONCERNS: 6e111bc + 1ede74e (Arrow buffers given back after each month). 1218 passed, 2 skipped, 38 warnings; 433 crowding tests pass with -W error; 1436 saved old results identical; 17/17 deliberate mistakes caught.
  - Measured at 58 months (48.1M rows), all at pressure level 2: until 869 MB; station_days 830 MB; shares 964 MB. baseline_sections: 1000 MB at 29 months (24M rows), about 1.23 GB estimated at 48M, not measured because it was over level 2's 1 GB limit. Times: until 6.06 s; shares 1.72-1.82 s per call (72 calls about 2.3 min). All targets met (until < 1.0 GB, users < 1.8 GB).
  - Ruling R47: accept that station_days can differ in the last bits (<= 1.5e-11) when FLOAT riders for one day are split across two month files. normalise gives int64 riders, which are always exact. — the designed promise covers normalise output — no cost for real data.
  - Ruling R48: accept dropping a string category list saved in a file. It closes a leak in today's code. — safer — no cost.
  - Ruling R49: accept 1ede74e, which wasn't in the design, subject to review. — without it, until needs about 1.5 GB — cost: review only.
  - Review next on f63fdcc..1ede74e (opus).
- S12-05c review (a53e8705ab3fe6c11): spec ❌ (2 plan-mandated differences), quality Needs fixes, with no code change required. The leak protection is careful, the comparison baseline faithful, 1ede74e is correct and safe, and the tests catch the deliberate mistakes.
  - Ruling R50: accept that -0.0 riders come back as 0.0 (riders are stored as a category). — normalise gives int64 riders, so -0.0 can't happen — no cost for real data.
  - Ruling R51: accept that daily-total errors now come from `until` instead of `station_days()`, and that with several bad months, which error comes first can change. — this only happens with riders that can't be summed, which normalise can't produce. A tested error from loading is safer — low cost.
  - ⚠️ baseline_sections at 58 months: not measured (level 2); estimated at 1.23 GB, under the 1.8 GB target. Task 6 measures the whole process (main + workers) and must run baseline_sections at full size only at pressure level 1. Otherwise Task 11 measures it. Not a gap in this story.
  - ⚠️ until takes 6.06 s vs the expected ~3 s: accepted. Task 6 opens about 27 Historys, so about 2.7 min; fine.
  - ⚠️ pandas-3 dtype behaviour: crowding runs with the lock file's pandas 3.0.6 (py314). Task 13's image must use the lock's pins (already planned). machine_learning_files/requirements.txt (pandas>=2.1) isn't used for crowding. Pass on to Task 13: assert pandas>=3 in requirements-crowding.
  - Fix round 1 (docs only), sent to abd644bc1114a6945: limit the class docstring (552-553) to normalise output, and soften the 1ede74e comment (605-606) + report claim (Minor 2). FIX_BASE 1ede74e.
Task 5c: minor (deferred): the riders re-sum path unpacks every column, not only riders (source.py:614); the report claim is wrong
Task 5c: minor (deferred): move the type-reconciliation block into a helper (source.py:609-618)
Task 5c: minor (deferred): no test checks that release_unused is called
Task 5c: minor (deferred): test tidiness (blank lines at test_crowding_source.py:1512, double _unpack call at 1574, nonlocal swap at 1422)
- S12-05c fix round 1: done at 99ced45 (docs only; 263 source tests pass). Scoped re-review next on 1ede74e..99ced45 (sonnet).
Task 5c: fix round 1/5 (1 addressed, 0 open; commits 1ede74e..99ced45; re-review af800b3fe71889db3 clean). CI passed on 1ede74e.
Task 5c: complete (commits f63fdcc..99ced45, review clean)
- Ruling R52: split Task 6 into 6a (scoring, ship rule, guards, periods) and 6b (stages, CLI, replay, memory), done in order. Decisions D1-D11 are in task-6-decisions.md. — Task 6 is too big for one dispatch (CLAUDE.md sizing) — cost: one more review.
- Ruling R53: actuals come from one History at the last day of the test period (2026-10-31), not one per month. Forecasts open one History per month in turn. — that's at most two History objects, and the test can never read November — low cost.
- Ruling R54: ship-rule values move to configs/crowding.yaml (`ship_rule`), and a test asserts them, so stage tests can use smaller periods. — testability; the real values are fixed by that test — low cost.
- S12-06a: dispatched (opus), BASE dd7ed35
- S12-06a: implementer (a536846b39eb175e5) DONE_WITH_CONCERNS at 53252e4 (76 new tests in about 2.8 s; 1294 passed, 2 skipped, 38 warnings; 42/43 deliberate mistakes caught, and the survivor is covered). Review next on dd7ed35..53252e4 (opus).
  - Pass on to 6b (Ruling R55): evaluation/outputs/ is gitignored. 6b adds a narrow .gitignore exception for evaluation/outputs/crowding/*.json, so stage reports can be committed and require_committed works.
  - Pass on to 6b (Ruling R56): filter forecasts and baselines to scored_days before section_errors and station_errors, so 2026-10-31 is never scored against zero actuals. Add a test.
  - Pass on to 6b (Ruling R57): code_identity also counts untracked *.py under crowding/ as dirty. — an untracked module a stage imports would otherwise make the code version untraceable — low cost.
  - R55 detail: `.gitignore` has `evaluation/outputs/` as a whole directory, and git won't re-include a file inside an excluded directory. 6b must change it to `evaluation/outputs/*`, then add `!evaluation/outputs/crowding/`, `evaluation/outputs/crowding/*` and `!evaluation/outputs/crowding/*.json`. It must check with `git check-ignore` that the other outputs stay ignored.
- S12-06a review (ae9ce5cbe8ba80266): spec ❌ (D4 partly missed), quality Needs fixes. The rule arithmetic, scoring and write_report are correct.
  - Important 1: require_committed accepts a path through a symlinked parent directory into another repo. Fix round 1.
  - Important 2: code_identity misses skip-worktree and assume-unchanged edits (D4). Fix round 1.
  - ⚠️ a missing day inside a stored month: resolved. write_months writes a month only when all its calendar dates are present (Task 2), and normalise checks for date gaps across the whole network. A stored month can't have a missing day, so not a gap.
  - Fix round 1 sent to a536846b39eb175e5, FIX_BASE 53252e4.
Task 6a: minor (deferred): the allowance-size tests are loose (add tests at 2e-12 relative)
Task 6a: minor (deferred): Decision.rules is a mutable dict inside a frozen dataclass
Task 6a: minor (deferred): section names the network doesn't know count as outside instead of raising
Task 6a: minor (deferred): hash-object applies .gitattributes filters (use --no-filters)
Task 6a: minor (deferred): a failed write_report leaves a partial file that blocks a rerun
- S12-06a fix round 1: done at c6a055b (79 tests pass with -W error; also compares raw bytes with --no-filters, and refuses '..' and same-repo symlinked folders). Scoped re-review next on 53252e4..c6a055b (sonnet).
Task 6a: fix round 1/5 (1 addressed, 1 open: require_committed still accepts a committed symlink to ANOTHER repo's top level, because the walk breaks on resolve()==top before checking is_symlink(); commits 53252e4..c6a055b; re-review a970f76ab137dceeb)
Task 6a: minor (deferred): _hidden_changes reports dirty with autocrlf/eol=crlf/LFS/ident, or a tracked symlink or submodule under crowding/ (fails closed; not realistic here)
- 6a fix round 2 sent to a536846b39eb175e5, FIX_BASE c6a055b.
- 6a fix round 2: done at 11e9777 (80 tests pass with -W error). Scoped re-review next on c6a055b..11e9777 (sonnet).
Task 6a: fix round 2/5 (1 addressed, 0 open; commits c6a055b..11e9777; re-review a902968aaf9333810 clean, 8 symlink probes as expected)
Task 6a: minor (deferred): a symlink above the repo is refused if it sits inside another working tree (conservative)
Task 6a: complete (commits dd7ed35..11e9777, review clean)
- S12-06b: dispatched (opus), BASE 89be747
- S12-06b: implementer DONE_WITH_CONCERNS, commit 40bad44 (3 files, no trailer), pushed to feature/bart-crowding. 1340 passed, 2 skipped.
  - Memory: 1 worker 940 MB whole tree; +~150 MB/worker SARIMA, +~190 MB/worker Prophet. 4-worker run could not finish under 1 GB cap (pressure level 2). Projected full-size 4 workers 2.3-2.5 GB.
  - Ruling R58: default workers = 4, recorded as projected, not measured. Task 11 (first real run) measures 4 workers at full size before the real evaluation; if over 2.5 GB, drop to 2. — the 1 GB cap at level 2 makes a full 4-worker run unsafe on this Mac now — cost: one measurement in Task 11.
  - Implementer additions to check in review: config sha256 guard (comparison/test refuse if config differs from selection report); cfg is a path; History opened twice per month in selection (two passes), never more than two at once.
  - S12-06b review: dispatched (opus), package review-89be747..40bad44.diff
- S12-06b review: CHANGES_REQUESTED (task-6b-review.md). 1 Important (I1 replay open-day), 9 Minor.
  - Ruling R59: I1 fixed per plan — replay scores a month from its own file alone, through last_full_day, left_out may hold only the last day; "waiting for data" only when the target file is missing. The later full-month score belongs to Task 8 (archive.py), never an overwrite of the replay. — plan line 18 open-day rule and Task 15 expect it — low cost.
  - Ruling R60: config sha256 guard stays strict: any byte change to the config between selection and comparison/test is refused; changing config means rerunning from selection. — keeps the evaluation honest; replay is exempt (Task 15 runs months later).
  - Ruling R61: fix M1-M9 in the same round (M4: fold untracked-*.py into code_identity and update the 6a test; M5: --workers default 4, help says projected).
  - S12-06b fix round: dispatched (opus).
- S12-06b fix round: DONE, commit c02ff7c (2 files, no trailer), pushed. 1348 passed, 2 skipped (py314 suite, assistant/api ignored as before).
  - Ruling R62: calendar-dated replay always leaves out its own last day, even if the next month's file exists. — keeps a replay's result the same whatever arrived later; the full-month score is Task 8's archive.py only — Task 15 must expect left_out on every replay.
  - Note: comparison no longer reaches the history_start check (config guard refuses first); selection still checks it. Accepted.
  - S12-06b scoped re-review: dispatched (opus), package review-40bad44..c02ff7c.diff
- S12-06b scoped re-review: APPROVED (task-6b-rereview.md). S12-06b DONE (40bad44 + c02ff7c).
  - Deferred Minors for final review: N1 (config-committed refusal runs after actuals load, evaluate.py:1055-1066), N2 (replay: earlier parquet left if a later write fails, evaluate.py:1238-1239).
- S12-07: dispatched (opus), BASE = board commit after c02ff7c.
- S12-07: implementer DONE, commit 4b55f8d (4 files, no trailer), pushed. 1393 passed, 2 skipped. Worst-case table 3.3 MB.
  - Pass on to 8a/8b: build_table trusts given day_types; caller must build them with contract.day_type(d, cfg). Thresholds add one 12-week reconstruction per scored month and per replay (Task 11 measures).
  - S12-07 review: dispatched (opus), package review-aa0a72d..4b55f8d.diff
- CHECKPOINT 2026-12-09 (5-hour usage 95%): S12-07 review NOT dispatched. Nothing in flight.
  - RESUME: dispatch opus task review of 4b55f8d using review-aa0a72d..4b55f8d.diff, task-7-brief.md, task-7-report.md, spec §8; ask reviewer to judge the 8 open choices in task-7-report.md and the cost of threshold reconstruction for a waiting replay. Then fix loop, board S12-07 done, then S12-08 (Task 8a).
