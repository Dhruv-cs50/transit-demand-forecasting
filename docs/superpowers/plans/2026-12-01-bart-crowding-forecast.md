# BART Crowding Estimates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task (the repo owner's CLAUDE.md already chooses specialist subagents). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show an hourly crowding label on BART trips without changing their order. Labels come from station-day forecasts that are saved in advance and scored in public.

**Architecture:** A new offline package, `crowding/`, turns BART hourly trip files into station-day forecasts, splits them by hour and destination, and assigns riders to track sections. A separate Cloud Run job saves and scores forecasts in a new bucket. The assistant reads one small JSON table from memory and never waits for it.

**Tech Stack:** Python 3.14 for `crowding/` (pandas, statsmodels, Prophet, pyarrow, at the versions in `requirements-lock.txt`); Python 3.11, FastAPI and httpx for `assistant/`; plain JS and React for the site; Cloud Storage and a Cloud Run job.

**Spec:** `docs/superpowers/specs/2026-12-01-bart-crowding-forecast-design.md` (approved 2026-12-01). If this plan and the spec disagree, the spec wins: stop and report it.

## Global Constraints

- **Periods (target months):** selection 2024-07..2025-06; gap 2025-07; comparison 2025-08..2026-07; test 2026-08..2026-10. Each month M uses a cutoff at the end of M-2. History starts 2022-01-01.
- **Ship rule:** use the station method only if all three hold: comparison WAPE at least 5% lower than the baseline (relative); lower WAPE than the baseline in at least 8 of 12 comparison months (a tie is not a win); pooled test WAPE no higher than the baseline. Otherwise ship past averages and say so. Never retune after the test.
- **Service day:** 03:00-02:59 Pacific. Service hours are numbered 3..26 (24 = midnight-1 AM of the next calendar day).
- **Month ends (calendar-dated files):** the last service day's 12-3 AM trips are in the *next* month's file. A month still counts as complete once all its calendar dates are present, but its last service day stays **open**. At any cutoff, live or backtest, models use only rows dated on or before the cutoff, and fit only through the last full service day. `data_through` and the 62-day limit still use the cutoff. A first score leaves the open day out for both methods and shows the days covered. The test reads rows through 2026-10-31, so it scores 91 of its 92 days; this is fixed before any results exist. Service-dated files have no open day.
- **Labels:** `Quieter time` at or below the 33rd percentile, `Busy time` above the 67th, otherwise `Moderate`. Percentiles use that section-direction's operating hours over the 12 complete Monday-Sunday weeks before the cutoff. Fallback copy: `No crowding estimate`. Note copy: `Estimated riders on this section, not seats or a live count.`
- **Freshness:** use a forecast only when `service_date - data_through <= 62 days`. Riders see month-ahead forecasts only.
- **No leakage:** model code reads ridership only through `History`, which cannot return rows after its cutoff.
- **Wording:** section "actuals" are always called **reconstructed**. Never claim seats, live crowding, better travel times or coverage we don't have. Crowding never reaches the language model or the ranking.
- **Data:** nobody works around BART's download block. Raw files never go in git.
- **Unchanged:** the existing bucket, `transit-ingest`, its IAM, `machine_learning_files/cloud_store.py`, the API and the monthly SARIMA path. These artifacts stay byte-identical: feature store `6cde32d4`, leaderboard `d0d66f03`, results `8f708b71`, LaTeX `849f1672`, Caltrain store `6f96553a`, and all existing `website/data/*.json`.
- **Latency (warm, with a refresh running):** options p50 <= 2.0 s and p95 <= 3.5 s; done p50 <= 4.0 s and p95 <= 7.0 s. Do not change CPU or scaling, and stay within the live limit of 10 questions an hour.
- **Cloud:** create nothing until the user approves the Task 13 cost estimate. Go live only after the user approves the preview. Earlier standing permission covers neither.
- **Environments:** run `crowding/` tests and the benchmark with `~/.venvs/tdf-py314/bin/python`, and assistant tests with `~/.venvs/tdf-assistant-py311/bin/python`. The job image uses Python 3.14 and the same pins as the lock file.
- **Git:** commit with explicit paths (`git add -N` for new files first) and include the attribution line the session requires. Branch from `design/bart-crowding`. Do not merge to `main` before Task 16's approval. `origin/nov15-assistant-claude` is unmerged and also edits `assistant/service.py`, so keep edits there small; whichever branch merges second resolves the conflict.

## Review Focus

Each line has a test in the task named.

1. **A full-year file is uploaded again with one old month revised:** that month's original score stays, a revised score is added, and unchanged months are not rescored (Task 8).
2. **A station has no rows on a day the rest of BART ran:** count zero riders. Do not drop the day or reject the file (Task 2).
3. **A trip at 12:20 AM on the 1st:** use the previous service day, even when it falls in last month's forecast (Task 9).
4. **Google leaves out a BART leg's stop or time, or uses an ambiguous station name:** show `No crowding estimate` for the whole trip (Task 9).
5. **An upload is cut off or has changed columns:** reject it, publish nothing new, and keep serving the last good forecast (Tasks 2 and 8).

## Order and stop points

| Track | Tasks | May start |
| --- | --- | --- |
| **A. Offline code on made-up data** | 1-8 | After the user approves this plan. No real data or cloud needed. |
| **B. Real data** | 11, then 12 | When the files arrive. Task 11 needs Tasks 1-3; Task 12 needs Tasks 1-7. |
| **C. Rider-facing code** | 9, then 10 | After Task 12's result is shown to the user |
| **D. Cloud and release** | 13-16 | Task 13 after Tasks 8 and 12; **Task 14 after the user approves the estimate**; Task 15 once December's file arrives; **Task 16 after Tasks 9, 10 and 15. Its release needs the user's approval of the preview.** |

Track A before the Phase 0 check is a deliberate risk. If the data turns out to be unusable, some of that code is wasted. Every assumption about the file format lives in `configs/crowding.yaml` and `crowding/source.py`, so a format difference should change only those two files. Nothing may report a real result until `source_contract.confirmed` is true.

Task 1 comes first. Tasks 2 and 3 touch different files and can run in parallel. Then do 4 → 5 → 6 → 7 → 8. Task 6 can be written after Task 5, but real runs wait for Task 12.

**Date check:** if Task 12 is not finished by 2026-12-22, tell the user that the first full live month will probably be February. January's forecast must be saved before 2027-01-01 00:00 Pacific. Never skip a check to meet the date.

## File map

| File | Responsibility |
| --- | --- |
| `configs/crowding.yaml` | File-format assumptions, periods, holidays, candidate models, disruption dates |
| `crowding/contract.py` | Config, service days, day types, `wape_pct` |
| `crowding/source.py` | Check and normalise raw files; the `History` boundary |
| `crowding/network.py`, `scripts/build_bart_network.py`, `data/crowding/network.json` | Schedule-based network, paths and rider assignment |
| `crowding/stations.py` | Daily SARIMA and Prophet station forecasts |
| `crowding/sections.py` | Share splitting, section forecasts and the past-average baseline |
| `crowding/evaluate.py` | Selection, comparison and test stages, the ship rule, the replay |
| `crowding/table.py` | Label thresholds and the serving JSON |
| `crowding/archive.py` | Create-only forecasts, live rule, official version, scores |
| `crowding/job.py`, `crowding/upload.py` | Monthly job and raw-file upload |
| `assistant/crowding.py` | Non-blocking table refresh and trip lookup, with no pandas |
| `Dockerfile.crowding`, `requirements-crowding.txt`, `cloudbuild.crowding.yaml`, `docs/crowding.md` | Job image and runbook |

---

## Track A: offline code

### Task 1: Contract and configuration

**Files:** Create `configs/crowding.yaml`, `crowding/__init__.py`, `crowding/contract.py`. Test `tests/test_crowding_contract.py`.

**Interfaces (produced):**
- `load_config(path: Path = Path("configs/crowding.yaml")) -> dict`
- `require_confirmed(cfg: dict) -> None` raises `UnconfirmedSource` unless `source_contract.confirmed` is `True`
- `service_slot(day: date, hour: int, date_meaning: Literal["calendar", "service"]) -> tuple[date, int]`
- `day_type(day: date, cfg: dict) -> Literal["weekday", "saturday", "sunday_holiday"]`
- `is_sunday_service(day: date, cfg: dict) -> bool` (holidays only, not ordinary Sundays)
- `cutoff_for(month: str) -> date` (the end of month M-2); `month_days(month: str) -> list[date]`
- `wape_pct(actual: np.ndarray, forecast: np.ndarray) -> float` raises `ValueError` for NaN, different shapes or a zero actual total. It keeps rows whose actual is zero.

`configs/crowding.yaml` contains:
- `source_contract: {confirmed: false, hour_meaning: exit, date_meaning: calendar, columns: [date, hour, origin, destination, riders]}`. All of these are assumptions until Task 11.
- `history_start: "2022-01-01"` and the periods from Global Constraints
- `holidays.sunday_service`: New Year's Day, Memorial Day, July 4, Labor Day, Thanksgiving and Christmas. Task 11 confirms these against BART's published holiday schedule. Other US federal holidays get the `other_holiday` flag and keep their normal day type.
- `transfer_minutes: 5`, `stale_days: 62`, `disruptions: []` (each entry: date, reason, source)
- Candidates, in tie-break order:
  - `sarima`: order `[1,0,1]` or `[0,1,1]`, seasonal `[0,1,1,7]`, `fourier_k` 2 or 4
  - `prophet`: `yearly_order` 4 or 8, `changepoint_prior_scale` 0.05
  - `share_weeks: [8, 12, 26]`, `share_alpha: [0, 1]`, `baseline_days: [4, 8]`

- [ ] **Step 1: Write the failing tests.**

```python
def test_service_day_starts_at_three_am():
    assert service_slot(date(2026, 12, 1), 2, "calendar") == (date(2026, 11, 30), 26)
    assert service_slot(date(2026, 12, 1), 3, "calendar") == (date(2026, 12, 1), 3)
    assert service_slot(date(2026, 12, 1), 0, "service") == (date(2026, 12, 1), 24)

def test_month_ahead_cutoffs():
    assert cutoff_for("2026-12") == date(2026, 10, 31)
    assert cutoff_for("2027-01") == date(2026, 11, 30)

def test_fixed_periods_do_not_overlap():
    p = load_config()["periods"]
    assert p == {"selection": ["2024-07", "2025-06"], "gap": ["2025-07", "2025-07"],
                 "comparison": ["2025-08", "2026-07"], "test": ["2026-08", "2026-10"]}
    assert cutoff_for("2025-08") == date(2025, 6, 30)

def test_wape_keeps_zero_rows():
    assert wape_pct(np.array([0.0, 100.0]), np.array([10.0, 100.0])) == 10.0

def test_unconfirmed_source_is_refused():
    with pytest.raises(UnconfirmedSource):
        require_confirmed({"source_contract": {"confirmed": False}})
```

  Also add `test_christmas_is_sunday_holiday_and_veterans_day_2026_is_weekday`.
- [ ] **Step 2:** Run `~/.venvs/tdf-py314/bin/python -m pytest -q tests/test_crowding_contract.py`. Expected: FAIL, `No module named 'crowding'`.
- [ ] **Step 3:** Implement the functions above. Clock-change days keep the source's wall-clock hour: the repeated autumn 1 AM hour is one slot, and the missing spring 2 AM hour stays empty. Add a test for each.
- [ ] **Step 4:** Run it again. Expected: PASS. Run the full py314 suite: `python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): contract and configuration`.

### Task 2: Source checks and the leak-proof history

**Files:** Create `crowding/source.py`, `tests/fixtures/crowding/hourly_unconfirmed.csv`, `tests/fixtures/crowding/README.md` (says the data is made up and its format unconfirmed). Test `tests/test_crowding_source.py`.

**Interfaces:**
- Consumes: Task 1; `bart_stations.API_TO_CODE` and `bart_stations.CODES`.
- Produces:
  - `normalise(raw: Path, cfg: dict, as_of: date) -> pd.DataFrame` reads `.csv` or `.csv.gz` and returns `calendar_date, service_date, origin, destination, service_hour, riders`. It raises `SourceError`, whose message starts with the failed check: `columns`, `unreadable`, `station`, `duplicate`, `negative`, `missing_date` or `future_date`.
  - `combine(frames: list[pd.DataFrame]) -> pd.DataFrame` joins the yearly files **before** months are written, because December 31's 12-3 AM trips are in the next year's file. Duplicate rows across files raise `SourceError("duplicate ...")`.
  - `write_months(trips: pd.DataFrame, root: Path) -> dict[str, MonthInfo]` writes `trips/YYYY-MM.parquet` by service month. A month is written once all its calendar dates are present. The parquet keeps the open day's rows, and each row has its source `calendar_date`.
  - `MonthInfo(content_sha256: str, body_sha256: str, last_day_complete: bool)`. Hashes use sorted rows as UTF-8 CSV, so they don't depend on the parquet version. `content_sha256` covers full service days only. `body_sha256` covers every day except the last.
  - `station_days(trips: pd.DataFrame, days: list[date]) -> pd.DataFrame` returns `service_date, station, riders` for all 50 codes on every given day, with missing station-days as 0.
  - `History.until(root: Path, cutoff: date) -> History` reads only rows with `calendar_date <= cutoff`, or `service_date <= cutoff` for service-dated files. It has `.cutoff`, `.last_full_day` (the day before the cutoff for calendar-dated files, otherwise the cutoff), `.station_days()` through `last_full_day`, `.trips(start: date, end: date)` and `.complete_weeks(n: int) -> list[date]` (every day in the last `n` Monday-Sunday weeks that end by `last_full_day`, oldest first). Reading past the cutoff raises `LeakError`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_station_without_rows_counts_zero_riders(trips):
    days = station_days(trips, [date(2026, 11, 2)])
    assert len(days) == 50
    assert days.set_index("station").riders["OA"] == 0

def test_history_cannot_read_past_cutoff(root):
    h = History.until(root, date(2026, 10, 31))
    assert h.station_days().service_date.max() <= date(2026, 10, 31)
    with pytest.raises(LeakError):
        h.trips(date(2026, 10, 1), date(2026, 11, 1))

@pytest.mark.parametrize("bad", ["columns", "unreadable", "station", "duplicate",
                                 "negative", "missing_date", "future_date"])
def test_bad_file_is_rejected(bad, make_raw):
    with pytest.raises(SourceError, match=f"^{bad}"):
        normalise(make_raw(bad), CFG, as_of=date(2026, 12, 1))
```

  For `unreadable`, `make_raw` cuts a `.csv.gz` file in half. Also add:
  - `test_content_hash_ignores_row_order`
  - `test_changing_one_old_month_changes_only_its_hash`
  - `test_november_file_alone_allows_a_november_30_cutoff`: the month is written, `last_day_complete` is false, and `last_full_day` is November 29
  - `test_december_hours_are_hidden_from_a_november_cutoff`, even when December's file is already there
  - `test_next_file_completes_the_last_day`: `content_sha256` changes and `body_sha256` doesn't
  - `test_december_31_after_midnight_comes_from_the_next_years_file`
  - `test_monthly_totals_are_preserved`
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_source.py`. Expected: FAIL, module not found.
- [ ] **Step 3:** Implement. Read each calendar year's file in chunks and store months by service date. Check dates across all of BART, not per station. The 12-3 AM rows on 2022-01-01 belong to 2021, so leave them out and count them.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): check hourly files and block leakage`.

### Tasks 5b and 5c: Fit the full data in 8 GB (added 2026-12-01, after Task 5's measurements)

Run these after Task 5 and before Task 6. Task 5 estimated that the full data (about 48 million rows) would need 8-9 GB in `combine` and up to 5.4 GB with `History`. The Mac running this has 8 GB.

- **5b, writing:** add `combine_and_write(frames: Iterable[pd.DataFrame], root: Path, *, date_meaning: DateMeaning) -> dict[str, MonthInfo]` to `crowding/source.py`. For tables from `normalise`, it must match `combine` followed by `write_months` exactly, but it handles one yearly table at a time using temporary monthly files. Nothing in `root` changes until every table passes its checks. **Tasks 8, 11 and 12 use it for the full data, and never use `combine` there.**
- **5c, `History`:** keep each month's rows in memory in a compact form, and keep daily station totals separately. Its public interface and leak rules don't change, and it still keeps no path.
- **Done when:** results, hashes and errors match the old code (apart from the error for no input tables); the leak and crash tests pass; and measurements, scaled up where needed, stay under about 2.5 GB at 48M rows.
- **Task 6:** keep at most two `History` objects across all processes, read actuals month by month, and measure the main process and its workers together before choosing the number of workers.

### Task 3: Network, paths and rider assignment

**Files:** Create `crowding/network.py`, `scripts/build_bart_network.py`, `tests/fixtures/crowding/toy_network.json`, `tests/fixtures/crowding/gtfs_small/`. Test `tests/test_crowding_network.py`. Task 11 creates `data/crowding/network.json` and `data/crowding/MANIFEST.md`.

**Interfaces:**
- `network.json` has:
  - `version: 1`, `feed_sha256`, `source_url`, `published_on`, `valid_from`, `valid_to`
  - `patterns: [{id, day_types, stations, offsets_min}]`, one per direction. Offsets are departures, except for the last station, which is an arrival.
  - `operating: {day_type: {"EM>MT": [5, ..., 25]}}`
- `load_network(path: Path) -> Network`, with `.sha256`, `.sections(day_type) -> tuple[str, ...]`, `.operating(day_type) -> set[tuple[str, int]]`, `.path(origin, destination, day_type) -> Path`, and `.direct(origin, destination, day_type) -> tuple[tuple[str, float], ...] | None`.
- `Path` has `.sections: tuple[tuple[str, float], ...]` (each section and the minutes until it starts) and `.total_min: float`.
- `assign(trips: pd.DataFrame, network: Network, cfg: dict) -> AssignResult`
  - `trips` has the Task 2 columns.
  - `.sections` has `service_date, section, service_hour, riders`.
  - `.same_station`, `.clamped` and `.unassigned` are rider counts. Each section is written `"FROM>TO"`.

**Rules:**
- **Path:** the shortest scheduled travel time plus `transfer_minutes` for each transfer. Break ties by fewest transfers, then by the list of station codes. Only patterns that run on that day type count.
- **Timing:** riders are spread evenly across their hour. A section starts `m` minutes into a trip of `T` minutes. For entry hours, use `x = m`: give `1 - frac(x/60)` of the riders to hour `h + floor(x/60)`, and the rest to the next hour. For exit hours, use `x = T - m`: give `1 - frac(x/60)` to hour `h - floor(x/60)`, and the rest to the hour before it.
- **Edges:** keep hours outside 3..26 in the nearest valid hour and count them in `clamped`. Same-station trips use no section and are counted. A valid pair with no path raises `NoPath`; nothing is silently dropped.
- **Direct legs:** return a result only if every direct pattern for that day type uses the same sections; otherwise return `None`. Use the median offset.

- [ ] **Step 1: Write the failing tests.** The toy network has an `A-B-C` pattern with offsets 0, 10 and 30.

```python
def test_entry_hour_moves_riders_forward():
    got = by_section_hour(assign(one_trip("A", "C", hour=8, riders=60), TOY, cfg("entry")))
    assert got == {("A>B", 8): 60, ("B>C", 8): 50, ("B>C", 9): 10}

def test_exit_hour_moves_riders_back():
    got = by_section_hour(assign(one_trip("A", "C", hour=8, riders=60), TOY, cfg("exit")))
    assert got == {("A>B", 7): 30, ("A>B", 8): 30, ("B>C", 7): 20, ("B>C", 8): 40}

def test_every_section_on_the_path_gets_every_rider():
    r = assign(many_trips(), TOY, cfg("exit"))
    assert r.unassigned == 0
    assert r.sections.riders.sum() == pytest.approx(expected_rider_sections())

def test_patterns_that_disagree_give_no_direct_leg():
    assert SPLIT.direct("A", "D", "weekday") is None
```

  Compare the rider dictionaries with `pytest.approx`. Also test a transfer that adds 5 minutes, tie-breaking, riders moved past hour 26, same-station trips, a weekday-only pattern, and a GTFS fixture that produces the expected network JSON twice, byte for byte.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_network.py`. Expected: FAIL.
- [ ] **Step 3:** Implement. `scripts/build_bart_network.py --gtfs ZIP --source-url URL --published-on DATE --out PATH` uses only the standard library. For each route, direction and day type, it keeps stop patterns that make up at least 5% of trips and uses median run times. `operating` includes every hour with a scheduled departure. The station map must cover all 50 codes exactly, or the script exits 1.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): network and rider assignment`.

### Task 4: Daily station forecasts

**Files:** Create `crowding/stations.py`. Test `tests/test_crowding_stations.py`.

**Interfaces:**
- Consumes: `History`, Task 1.
- Produces:
  - `StationSpec(kind: Literal["sarima", "prophet"], params: dict)`, and `candidates(cfg) -> list[StationSpec]` (four SARIMA specs, then two Prophet specs)
  - `forecast_stations(history: History, days: list[date], spec: StationSpec, cfg: dict, workers: int = 1) -> StationForecast`, where `.rows` has `service_date, station, riders` and `.warnings` has one entry per station
  - `baseline_stations(history: History, days: list[date], n: int, cfg: dict) -> pd.DataFrame`, with the same columns as `.rows`

**Rules:**
- Fit `log1p(riders)` from `history_start` to `history.last_full_day`, forecast each day after it, and keep only the target days. Convert back with `expm1`, and set negative values to 0.
- SARIMA calls statsmodels `SARIMAX` directly, with **explicit** weekly orders. Its exog is `fourier_k` yearly pairs plus the Sunday-service and other-holiday flags. **Do not use `arima.get_sarima_orders("D")`: it returns the hourly order with season 24.** Do not edit `arima.py`.
- Prophet uses weekly and yearly seasonality and the same two holiday flags. Use only its point forecast (`uncertainty_samples=0`).
- A non-finite forecast raises `FitFailed(station)`. Record convergence warnings, but do not reject the model for them.
- The baseline averages the last `n` non-holiday days with the same weekday. For a Sunday-service holiday, use the last `n` non-holiday Sundays.

- [ ] **Step 1: Write the failing tests.**

```python
def test_daily_sarima_uses_a_weekly_season(history, sarimax_spy):
    forecast_stations(history, DAYS, SARIMA_SPEC, CFG)
    assert sarimax_spy.seasonal_order == (0, 1, 1, 7)
    assert len(sarimax_spy.calls) == 50

def test_changing_the_future_does_not_change_the_forecast(root):
    before = forecast_stations(History.until(root, CUTOFF), DAYS, SPEC, CFG).rows
    scramble_months_after(root, CUTOFF)
    after = forecast_stations(History.until(root, CUTOFF), DAYS, SPEC, CFG).rows
    pd.testing.assert_frame_equal(before, after)

def test_thanksgiving_baseline_uses_recent_sundays(history):
    got = baseline_stations(history, [date(2026, 11, 26)], 4, CFG)
    assert got.set_index("station").riders["EM"] == mean_of_last_sundays("EM", 4)
```

  Also test that each day has one finite, non-negative row for all 50 stations, two runs match exactly, and one worker and four workers give the same result. `test_changing_the_future...` runs once for each model type on a small set of stations.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_stations.py`. Expected: FAIL.
- [ ] **Step 3:** Implement with `ProcessPoolExecutor` when `workers > 1`, sorting results by date and station.
- [ ] **Step 4:** Run it. Expected: PASS. Confirm `git diff --stat origin/main -- models evaluation` is empty.
- [ ] **Step 5:** Commit `feat(crowding): daily station forecasts`.

### Task 5: Section forecasts and the baseline

**Files:** Create `crowding/sections.py`. Test `tests/test_crowding_sections.py`.

**Interfaces:**
- Consumes: `History`, `assign`, `StationForecast.rows`.
- Produces:
  - `shares(history: History, weeks: int, alpha: float, cfg: dict) -> pd.DataFrame` (`origin, day_type, service_hour, destination, share`)
  - `split(stations: pd.DataFrame, shares: pd.DataFrame, cfg: dict) -> pd.DataFrame`, with the Task 2 trip columns
  - `section_forecast(stations, shares, network, cfg) -> AssignResult`
  - `baseline_sections(history: History, days: list[date], n: int, network: Network, cfg: dict) -> pd.DataFrame`, with the same columns as `AssignResult.sections`

**Rules:**
- Shares use the last `weeks` complete weeks before the cutoff. `alpha` is added to each hour and destination cell seen for that origin since `history_start`, across all day types. Shares for each origin and day type must add up to 1 within 1e-9. If an origin has no riders for a day type, use its shares from all day types over the same weeks. If it has no riders at all in those weeks, raise `NoShares(origin)`.
- The baseline first assigns past trips with the **same network**, then averages by section, hour and comparable day using Task 4's rules. Missing cells count as 0.

- [ ] **Step 1: Write the failing tests.**

```python
def test_split_keeps_every_station_day_rider(station_rows, share_rows):
    got = split(station_rows, share_rows, CFG).groupby(["service_date", "origin"]).riders.sum()
    want = station_rows.set_index(["service_date", "station"]).riders
    np.testing.assert_allclose(got.sort_index(), want.sort_index(), rtol=1e-9)

def test_shares_use_only_complete_weeks_before_cutoff(root):
    h = History.until(root, date(2026, 10, 31))          # a Saturday
    assert max(h.complete_weeks(8)) == date(2026, 10, 25)

def test_missing_past_cell_counts_as_zero(history):
    # riders [40, 0, 0, 0] on the last four comparable days
    assert baseline_value(history, "A>B", 22, n=4) == 10.0
```

  Also test the all-day-type fallback, `NoShares`, adding `alpha`, scrambling the future for `shares` and `baseline_sections`, and that the forecast, baseline and reconstructed actuals all use the same `network.sha256`.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_sections.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): section forecasts and past-average baseline`.

### Task 6: Evaluation stages and ship rule

**Files:** Create `crowding/evaluate.py`. Test `tests/test_crowding_evaluate.py`.

**Interfaces:**
- Consumes: Tasks 1-5.
- Produces:
  - `ship_decision(comparison: pd.DataFrame, test: pd.DataFrame) -> Decision`. Each frame has `month, abs_err_model, abs_err_baseline, actual`. `Decision` has `.method: Literal["stations", "baseline"]` and `.rules: dict[str, bool]`.
  - `python -m crowding.evaluate {selection,comparison,test} --data ROOT --network PATH --out evaluation/outputs/crowding --workers N`
  - `python -m crowding.evaluate replay --target 2026-12 --cutoff 2026-10-31 --data ROOT --network PATH --method configs/crowding_method.json --out PATH`
  - The `test` stage also writes `configs/crowding_method.json`: `method`, the station spec, share and baseline settings, `network_sha256`, `code_commit` and the sha256 of each stage report.

**Rules:**
- Every stage calls `require_confirmed` first. Each writes one new report file and **refuses to run if that file exists**. There is no `--force`.
- **`selection`:** choose the station model by pooled station-day WAPE. With that model fixed, choose shares by pooled section WAPE. Choose the baseline's `n` by its own pooled section WAPE, and use the same `n` for its station-day scores. Break ties by config order. A candidate is out if any fit fails; if none are left, stop.
- **`comparison`:** needs a committed selection report. It uses those choices and the same network, and never searches.
- **`test`:** also needs a committed comparison report. Run it once and report it even if the comparison rules already failed.
- **Days:** score all 365 comparison days, and all test days except 2026-10-31, which is still open (see Global Constraints). Refuse to score any other open day.
- **Score** every operating section-hour, with missing values as 0. Report riders that fall outside operating hours as a separate share, for both the forecast and the reconstructed actual. Pool by adding absolute errors and actuals, never by averaging months.
- **Also report:** station-day WAPE; origin, destination and hour WAPE by month and day type; bias; section WAPE by month, day type and holiday; warnings; and how often the model's and baseline's labels match the reconstructed label. Label matching starts in Task 7, so report it as `null` until then. Task 7 fills it in before any real run.
- `replay` output always has `"kind": "backtest"`. It refuses to run if the method's network hash differs, or if the cutoff is not `cutoff_for(target)`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_exactly_five_percent_and_eight_wins_ships_stations():
    d = ship_decision(months(model=19, base=20, wins=8), months(model=20, base=20, n=3))
    assert d.method == "stations"

@pytest.mark.parametrize("comparison,test", [
    (months(model=19.01, base=20, wins=12), months(model=19, base=20, n=3)),
    (months(model=19, base=20, wins=7), months(model=19, base=20, n=3)),
    (months(model=19, base=20, wins=8), months(model=20.01, base=20, n=3)),
])
def test_any_failed_rule_ships_the_baseline(comparison, test):
    assert ship_decision(comparison, test).method == "baseline"

def test_stage_refuses_to_overwrite_its_report(tmp_path):
    (tmp_path / "test.json").write_text("{}")
    with pytest.raises(FileExistsError):
        run_stage("test", out=tmp_path, **ARGS)
```

  `months(...)` builds pooled totals with the exact WAPEs and number of wins given. Ties must not count as wins. Also test that the stages must run in order, uncommitted earlier reports are refused, every stage uses the right target months and cutoffs, two runs give the same report apart from `generated_at`, an unconfirmed source is refused, and the replay is labelled.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_evaluate.py`. Expected: FAIL.
- [ ] **Step 3:** Implement. Compare pooled totals and allow only 1e-12 for floating-point rounding.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): fixed evaluation stages and ship rule`.

### Task 7: Labels and serving table

**Files:** Create `crowding/table.py`. Modify `crowding/evaluate.py` (label matching). Test `tests/test_crowding_table.py`, `tests/test_crowding_evaluate.py`.

**Interfaces:**
- `thresholds(history: History, network: Network, cfg: dict) -> dict[str, tuple[float, float]]`
- `level(riders: float, p33: float, p67: float) -> Literal["quieter", "moderate", "busy"]`
- `build_table(sections: pd.DataFrame, cuts: dict, network: Network, meta: dict) -> dict` returns JSON version 1:

```json
{"version": 1, "forecast_id": "...", "forecast_type": "month_ahead", "method": "stations",
 "data_through": "2026-11-30", "created_at": "...Z", "network_sha256": "...",
 "stations": {"EM": "Embarcadero"}, "sections": ["EM>MT"],
 "day_types": {"2027-01-04": "weekday"},
 "days": {"2027-01-04": {"8": [[0, 9012, "busy"]]}},
 "direct": {"weekday": {"EM>PL": [[0, 0.0], [1, 2.0]]}}}
```

  `days` entries are `[section index, riders, level]`, with riders rounded to whole numbers after the level is set. `direct` entries are `[section index, start minute]`.

- [ ] **Step 1: Write the failing tests.** `test_level_boundaries` checks `level(33, 33, 67) == "quieter"`, `level(67, 33, 67) == "moderate"` and `level(67.1, 33, 67) == "busy"`. `test_thresholds_use_twelve_complete_weeks_and_all_operating_hours` also counts operating hours without riders as 0. `test_disruption_days_change_thresholds_but_not_scores` excludes them from thresholds only. Also test that future data does not change the thresholds, two builds are byte-identical when `created_at` is fixed, only operating section-hours are included, and a table for 50 stations and 31 days is under 5 MB.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_table.py`. Expected: FAIL.
- [ ] **Step 3:** Implement with `numpy.percentile(values, [33, 67])` (linear). Fill in the evaluation's label matching using the thresholds from each month's cutoff.
- [ ] **Step 4:** Run both test files. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): labels and serving table`.

### Task 8: Saved forecasts, scoring and the monthly job

**Files:** Create `crowding/archive.py`, `crowding/job.py`, `crowding/upload.py`. Test `tests/test_crowding_archive.py`, `tests/test_crowding_job.py`.

**Interfaces:**
- Consumes: Tasks 1-7; `cloud_store.Store`, `LocalStorage`, `GcsStorage` and `PreconditionFailed`. **Do not change `cloud_store.py`.**
- Produces:
  - `SavedAt = Callable[[Store, str], datetime]`. `gcs_saved_at` reads the GCS object's `time_created`, because `ObjInfo` has only `updated`. Tests inject their own function.
  - `ForecastBundle(manifest: dict, files: dict[str, bytes])`, whose `manifest["forecast_id"]` is the ID. `SavedForecast(forecast_id: str, manifest: dict, saved_at: datetime)`, where `saved_at` is the latest creation time among its files.
  - `save_forecast(store: Store, forecast: ForecastBundle) -> str` (returns the ID), `load_forecasts(store: Store, saved_at: SavedAt) -> list[SavedForecast]` (skips folders that are incomplete or fail a hash check, and logs them), `live_days(f: SavedForecast, saved_at: datetime) -> list[date]`, `official(forecasts: list[SavedForecast], month: str) -> SavedForecast | None`, `save_score(store: Store, score: dict) -> str | None` and `build_scorecard(store: Store) -> dict`
  - `python -m crowding.upload FILE --bucket URI --source-url URL --downloaded-on DATE`
  - `python -m crowding.job --bucket URI [--dry-run] [--correct FORECAST_ID --reason TEXT] [--check-late]`. Exit codes: 0 OK or nothing new; 1 check failed; 3 another run won the race.

**Bucket layout** (everything is create-only, apart from the two starred files):

| Object | Contents |
| --- | --- |
| `raw/hourly/<sha12>/<filename>` and `source.json` | Uploaded file; full sha256, source URL and download date |
| `forecasts/<type>/<YYYY-MM>/<id>/` | Method and baseline parquet files for stations and sections, the thresholds, the serving table, `network.json`, `manifest.sha256`, then `manifest.json` **last** |
| `backtests/<YYYY-MM>/<id>/` | Same files as a forecast, with kind `backtest`; never counted as live |
| `scores/<forecast_id>/<month content sha>.json` | One score per forecast and data version |
| `serving/tables/<id>.json` | Copy of an official or corrected month-ahead table |
| `serving/current.json` * | `{"tables": [{"object", "sha256", "first_date", "last_date"}]}`, with no overlapping dates |
| `serving/scorecard.json` * | Rebuilt from all saved scores |

**Rules:**
- **Manifest:** ID, type, cutoff, creation time, target dates, method settings, code commit, input hashes, GTFS version and feed hash, network hash, the hash of each file, `corrects` and `reason`. The separate `manifest.sha256` stores the manifest's own hash.
- **Schedule:** for a live forecast, the network's `published_on` must be known and earlier than the creation date, and `valid_from`..`valid_to` must cover every target day. Otherwise exit 1 and ask the user, because the spec doesn't cover that case. Score each forecast against actuals reconstructed with **its own saved `network.json`**, even if the job now uses a newer one.
- **Live days:** use the latest save time of all the forecast's files. A day is live only if that time is **before 03:00 Pacific on that day**. Every other day goes in a separate backtest row.
- **Official:** the first complete, valid month-ahead forecast saved for that month. A correction never replaces it, and needs both `--correct` and `--reason`. Riders may see a correction only for days that haven't started. `serving/current.json` switches from the official table to the correction at that date. Both get scored.
- **Scores:** the first score for a forecast is `original` and may leave out the month's open last day. When only that day has been added (a new `content_sha256` with the same `body_sha256`), add a `completed` score covering every day. Any other changed hash adds a `revised` score. The same hash adds nothing. Every score shows its days covered, and all of them stay visible.
- **Raw versions:** for each month, use the newest valid upload that contains the whole month, and record its hash. Older files and scores stay unchanged.
- **Run order:** check new files → score saved forecasts → refit → check the output → save forecasts → update `serving/` last, using generation checks. Forecast and baseline files are saved together. The thresholds saved with a forecast are also used to score its labels.
- **Targets:** when `L` is the latest complete month, save a month-ahead forecast for `L+2` if there isn't one yet, unless that month has ended. Save a refreshed forecast for any remaining days in `L+1`. Never serve refreshed forecasts. If the baseline shipped, it is the method used. The job requires a confirmed source and a `crowding_method.json` whose network hash matches.
- **Output checks:** all 50 stations on every target day; finite, non-negative values; riders preserved within 1e-6; and the average daily total between 0.5 and 1.5 times that of the last 8 complete weeks. Any failure exits 1, saves nothing, and leaves `serving/` unchanged.
- **Partial runs:** a forecast folder without a manifest is never served or scored. A retry uses a new ID.
- **Late file:** from the 11th, `--check-late` logs a JSON `ERROR` and exits 1 if the previous month is missing. It sends no emails.

- [ ] **Step 1: Write the failing tests.**

```python
def test_saved_forecast_cannot_be_overwritten(store):
    save_forecast(store, BUNDLE)
    before = snapshot(store)
    with pytest.raises(PreconditionFailed):
        save_forecast(store, replace(BUNDLE, files=CHANGED_FILES))   # same forecast_id
    assert snapshot(store) == before

def test_day_counts_as_live_only_before_three_am():
    f = saved_forecast(days=[date(2027, 1, 1), date(2027, 1, 2)])
    assert live_days(f, datetime(2027, 1, 1, 2, 59, tzinfo=PT)) == [date(2027, 1, 1), date(2027, 1, 2)]
    assert live_days(f, datetime(2027, 1, 1, 3, 0, tzinfo=PT)) == [date(2027, 1, 2)]

def test_correction_never_becomes_official():
    assert official([ORIGINAL, BETTER_CORRECTION], "2027-01").forecast_id == ORIGINAL.forecast_id

def test_revised_file_keeps_the_original_score(job_run):
    job_run(upload="2027_v1")
    job_run(upload="2027_v2_january_revised")
    # both files run through March, so neither month has an open last day
    assert [s["status"] for s in job_run.scores("2027-01")] == ["original", "revised"]
    assert [s["status"] for s in job_run.scores("2027-02")] == ["original"]

def test_bad_upload_keeps_last_good_table(job_run):
    good = job_run(upload="good").current()
    result = job_run(upload="cut_off")
    assert result.exit_code == 1 and result.current() == good
```

  Also test:
  - 2026-11 as the latest month → a January month-ahead forecast and a refreshed forecast for the rest of December
  - Served tables are never refreshed forecasts, and never overlap
  - A November-only file can create January's forecast
  - December's file scores 30 of 31 days as `original`; January's file then adds a `completed` score covering all 31
  - A forecast saved with an old network is scored with that network
  - An unknown publication date, or a schedule that doesn't cover the target days, exits 1
  - Scoring happens before refitting (check the call order)
  - A run stopped before `manifest.json` is saved changes nothing riders see
  - A race on `serving/current.json` exits 3
  - Live and backtest rows stay separate, and bad scores stay visible
  - Re-uploading the same file leaves the stored copy unchanged
  - A dry run writes nothing
  - `--check-late` exits 0 on the 10th and 1 on the 11th
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_archive.py tests/test_crowding_job.py`. Expected: FAIL.
- [ ] **Step 3:** Implement. `upload.py` records the file's sha256, source and download date, and never replaces a file. Logs are one JSON object per line and never include raw rows.
- [ ] **Step 4:** Run both files, then the full py314 suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): create-only forecasts and monthly job`.

---

## Track C: rider-facing code (starts after Task 12)

### Task 9: Assistant lookup

**Files:** Create `assistant/crowding.py`. Modify `assistant/config.py`, `assistant/station_data.py` and `assistant/service.py` (`options_event`, the start of `stream_chat`, `create_app`, the lifespan and the new endpoint). Test `tests/assistant/test_crowding.py`; also run `tests/assistant/test_service.py`.

**Interfaces:**
- `Settings.CROWDING_SOURCE: str = ""`, from the optional `CROWDING_SOURCE` env var. An empty value means the feature is off, so the current deployment keeps working.
- `station_data.find_station_code(name: str) -> str | None` uses the same matching as `find_station`. Unknown or ambiguous names return `None`.
- `CrowdingStore(source: str, http: httpx.AsyncClient, ttl_s: float = 900)`, with `.tables`, `.scorecard` and `.maybe_refresh() -> None`. `maybe_refresh` starts at most one background task and returns without waiting.
- `Table`: a frozen dataclass wrapping one checked Task 7 JSON table. `parse_table(raw: bytes) -> Table` raises `ValueError` if it is invalid.
- `estimate(option: TripOption, tables: tuple[Table, ...]) -> dict`
- `create_app` also allows one extra CORS origin from the optional `EXTRA_ORIGIN` env var, for previews only. It must be an exact `https://` origin with no wildcard. It is empty by default.
- `options_event(options, crowding: list[dict] | None = None)`. Each option gets a `crowding` key only when a list is passed.
- `create_app(..., crowding: CrowdingStore | None = None)`, for tests
- `GET /crowding/scorecard`:
  - 200 with `Cache-Control: public, max-age=300`
  - 503 `{"error": "waiting"}` if it hasn't loaded yet
  - 404 `{"error": "not_available"}` when the feature is off

A trip with an estimate gets:

```json
{"status": "estimated", "level": "busy", "label": "Busy time", "riders_per_hour": 9012,
 "section": {"from": "Embarcadero", "to": "Montgomery St."},
 "hour_start": "2027-01-04T08:00:00-08:00", "data_through": "2026-11-30",
 "forecast_type": "month_ahead", "method": "stations",
 "forecast_created_at": "2026-12-08T18:00:00Z", "bart_part_only": false,
 "note": "Estimated riders on this section, not seats or a live count."}
```

Otherwise it gets `{"status": "unavailable", "label": "No crowding estimate"}`.

**Rules:**
- Use only the standard library and `httpx`. Accept `gs://bucket` and `file:///path`. For GCS, get a token from the Cloud Run metadata server and use the JSON API's media download. Never log the token.
- Fetch with a 5 s limit, reject tables over 5 MB, and check the sha256 and version. Read local files and parse JSON with `asyncio.to_thread`. Replace `.tables` in one assignment, only after every table passes. Do the same for the scorecard, separately. Keep the last good copy if anything fails, and wait until the next `ttl_s` before retrying. Startup calls `maybe_refresh()` without waiting. `/chat` does the same when it starts streaming, and so does the scorecard endpoint. Do not add a timer.
- `bart_part_only` is true if the trip also has a transit leg from another agency. Walking legs don't count.
- Match each BART leg with `find_station_code` and the table's `direct` data for that service day. The leg's `depart` plus the section's start minute gives its hour. The service day and hour come from Pacific time and the 3 AM rule. Any missing name, time, direct path, date or section-hour makes the **whole trip** unavailable, and so does a forecast more than 62 days past its data.
- Choose the highest level, then the most riders, then the earliest section.
- Never change `TripOption`, the route cache, or what `build_digest` is given. If `estimate` raises, show `unavailable` and log only the exception's class.

- [ ] **Step 1: Write the failing tests.**

```python
def test_after_midnight_on_the_first_uses_the_previous_service_day():
    opt = bart_option("EM", "MT", depart=datetime(2027, 2, 1, 0, 20, tzinfo=PT))
    assert estimate(opt, (JANUARY_TABLE,))["hour_start"] == "2027-02-01T00:00:00-08:00"

@pytest.mark.parametrize("leg", [leg(depart=None), leg(from_stop=None), leg(to_stop="Oakland")])
def test_unmatched_bart_leg_hides_the_whole_estimate(leg):
    assert estimate(option(GOOD_LEG, leg), TABLES) == {"status": "unavailable", "label": "No crowding estimate"}

@pytest.mark.parametrize("state", ["off", "good", "missing", "corrupt", "stale"])
def test_only_crowding_changes(state, rig):
    got = rig(state).chat()
    assert without_crowding(got.options) == rig("off").chat().options   # order and contents
    assert got.digest == rig("off").digest                              # what the LLM sees
    assert got.calls == {"routes": 1, "extract": 1, "explain": 1}

def test_chat_does_not_wait_for_a_slow_refresh(rig):
    assert rig("slow", refresh_s=10).time_to_options() < 1.0
```

  `time_to_options` uses the app's fake routing and LLM services. Also test:
  - The 62nd day works, and the 63rd doesn't
  - A trip with two BART legs uses the busiest section
  - A BART and Caltrain trip says it covers only the BART part
  - Trips on only VTA or Caltrain show no estimate
  - Two trips in the same hour, section and direction get the same label
  - 20 calls at once start only one refresh
  - A changed or oversized file keeps the last good table
  - A slow table read doesn't delay startup
  - All three scorecard responses work, and CORS allows the site
  - `EXTRA_ORIGIN` allows only that exact origin; if it's unset or contains a wildcard, nothing extra is allowed
- [ ] **Step 2:** Run `~/.venvs/tdf-assistant-py311/bin/python -m pytest -q tests/assistant/test_crowding.py`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest -q tests/assistant`. Expected: all existing tests and the new ones PASS.
- [ ] **Step 5:** Commit `feat(assistant): crowding estimates without waiting`.

### Task 10: Panel labels and public scorecard

**Files:** Modify `website/assistant.js`, `website/assistant.css`, `website/sections.jsx`, `website/index.html` and `website/transit-demo.html` (bump the `?v=` numbers for changed files). There is no JS test harness, so verify in a browser.

**Interfaces:** Consumes Task 9's `crowding` object and `/crowding/scorecard`. Produces `window.TransitAssistant.apiBase(opts) -> string | null`, a public wrapper for `apiBaseFrom`, and a `CrowdingScorecard` component placed after `RouteAssistant`.

- [ ] **Step 1:** In `renderOptions`, show crowding as text, set with `textContent`. Add a label, `about N riders/hour`, the section and hour, `data through DATE`, and the note. Round to the nearest 100 riders from 1,000 up, and to the nearest 10 below that. Show `BART part only` when needed. If there's no `crowding` object, show nothing. If it's unavailable, show `No crowding estimate`. Say `Based on past averages` when the method is `baseline`.
- [ ] **Step 2:** Add the scorecard. For each month and forecast type, show **Live** or **Backtest**, the method, cutoff, days covered, and the station-day and **reconstructed** section WAPE for both the method and the baseline. Show the original score first, then any completed or revised scores, and official forecasts before corrections. A month without data says `Waiting for data`. If the endpoint returns 404, hide the section. For other errors, say `Scores are unavailable right now`. Say that the scores test trip forecasts, not how full trains were. If past averages shipped, say that too.
- [ ] **Step 3:** Run `node --check website/assistant.js` and `npx --yes esbuild@0.25.12 --loader=jsx < website/sections.jsx > /dev/null`. Expected: no errors.
- [ ] **Step 4:** Use `preview_start` to serve the site locally. Run the assistant with fake services and a local `CROWDING_SOURCE`. Check:
  - Busy, unavailable, feature-off, baseline and mixed-agency trips
  - A scorecard with live, backtest, revised, waiting and error states
  - A 375 px width, dark mode, keyboard-only use, and accessibility-tree text that makes sense without colour
  - No console errors, and no change to the order of the options

  Save screenshots for the PR.
- [ ] **Step 5:** Commit `feat(site): crowding labels and forecast scorecard`.

---

## Track B: real data (needs the user's files)

### Task 11: Phase 0 data check. **STOP POINT**

**Files:** Create `scripts/check_crowding_source.py`, `data/crowding/network.json`, `data/crowding/MANIFEST.md`, `docs/crowding-data-check.md`. Modify `configs/crowding.yaml`, and `crowding/source.py` only if the real format differs. Test: extend `tests/test_crowding_source.py` and `tests/test_crowding_network.py`.

**Needs:** hourly files for 2022-01 through 2026-10, plus 2026-11 when available, in a local folder the user names. Never move, change or commit them.

- [ ] **Step 1:** Write `python scripts/check_crowding_source.py --raw DIR --out docs/crowding-data-check.md`. It records each file's size, sha256, columns, date range, row count, stations and failed checks, without changing the files. Run it. If any month is missing, **stop and tell the user**. Offer to draft a data request to BART. Do not send it.
- [ ] **Step 2:** Find evidence for `hour_meaning`, `date_meaning`, the columns, the licence and the Sunday-service holidays. Use BART's own documentation where it exists. The data's shape can support the documentation but not replace it. **If a meaning or the licence can't be confirmed, stop and ask the user.** If the real format differs, add a small made-up fixture that copies it and update the parser test first. Never commit real rows. If `date_meaning` is `service`, also run the Task 2 month-end tests that way.
- [ ] **Step 3:** Compare the monthly origin-destination totals with the workbooks' `Total Trips`, by month and station, through 2025-12. **Before running this comparison, commit a tolerance and a reason for it** to `docs/crowding-data-check.md`. If any result is outside it, stop and report. Do not force a match. Say that the 2026 months can't be checked this way.
- [ ] **Step 4:** Get a GTFS schedule from an official source. Ask the user to download it if bart.gov blocks automated access. **Never print the 511 token** if 511 is used. Build `network.json`. Record the source, publication date and hash in `MANIFEST.md`. A schedule whose publication date can't be confirmed can be used only as the one fixed backtest network, with that limitation stated. A live forecast needs a confirmed publication date earlier than its creation time. Add real-network tests for:
  - A trip with a transfer
  - Embarcadero to Montgomery in both directions
  - A trip on the Antioch extension
  - A trip on the airport connector
  - Every pair of different stations, for every day type, which must have a connected path. List any pair that doesn't and stop.
- [ ] **Step 5:** Check that a sample month gives the same normalised hashes and section totals twice, and record the run time and memory use. List known major disruptions with sources in `disruptions`; do this before seeing any forecast scores. Set `confirmed: true` only if everything above passed. Run the full py314 suite. Expected: PASS.
- [ ] **Step 6:** Commit `data(crowding): confirm the source and network` and **show the user the report**. Its stop conditions decide whether Task 12 may start.

### Task 12: Phase 1 benchmark. **SHOW THE RESULT**

**Files:** Create `evaluation/outputs/crowding/{selection,comparison,test}.json`, `configs/crowding_method.json`, `docs/crowding-results.md`.

- [ ] **Step 1:** Process all the files into local monthly parquet files outside git. Time one station-model candidate for one month and estimate the full run: 6 candidates × 12 months × 50 stations = 3,600 station fits. Run longer stages in the background.
- [ ] **Step 2:** Run `selection` and commit its report. Run `comparison` and commit its report. Then run `test` **once** and commit its report with `configs/crowding_method.json`. If a stage crashes before writing its report, fix only the crash, record it, and run that stage again. Never change settings after seeing scores. If a bug is found after a report exists, stop and ask the user.
- [ ] **Step 3:** In `docs/crowding-results.md`, give every metric from the spec, the result of each ship rule and the method that ships, good or bad. Include the limits on what reconstructed section scores mean. Have a reviewer recompute the pooled WAPEs, month wins and decision from the reports.
- [ ] **Step 4:** Confirm the artifacts in Global Constraints still have the same hashes. Run the full py314 suite. Expected: PASS.
- [ ] **Step 5:** Commit `results(crowding): fixed benchmark and ship decision`. **Show the user the result.** The rules choose the method, so work continues without another approval.

---

## Track D: cloud and release

### Task 13: Job image, local checks and cost estimate. **APPROVAL NEEDED**

**Files:** Create `Dockerfile.crowding`, `requirements-crowding.txt`, `cloudbuild.crowding.yaml`, `docs/crowding.md`. Test `tests/test_crowding_requirements.py`.

- [ ] **Step 1:** Write `test_shared_pins_match_the_lock_file`: every package in both `requirements-crowding.txt` and `requirements-lock.txt` has the same version, and the packages `crowding/` imports are listed. Expected first run: FAIL. Then add the file, plus an exact `google-cloud-storage` version. Expected: PASS.
- [ ] **Step 2:** Build a `python:3.14-slim` image **locally** for linux/amd64. It holds only `crowding/`, the two `machine_learning_files` modules it imports (`cloud_store.py` and `bart_stations.py`), their `__init__.py`, the two crowding configs and the network. Include `GIT_SHA`, and set one BLAS thread. Check that the required files aren't excluded by `.dockerignore` or `.gcloudignore`. If Docker isn't available, stop and ask. Do not use Cloud Build before Step 5's approval.
- [ ] **Step 3:** Run the job in the image on `file:///` data with a full forecast. Run it again with the same inputs and check that the forecast files are identical. Compare section forecasts with the local py314 run. If their difference is over 0.5% WAPE, stop and investigate. Record the run time, peak memory, storage size and parity. On an Apple Silicon Mac, linux/amd64 runs under emulation, so treat the run time as a high estimate.
- [ ] **Step 4:** Using current official prices, estimate the monthly cost: one normal run, one retry, the job's memory and CPU, storage (all versions kept), requests, image storage and any schedule. State the assumptions, the free-tier effect, and the high estimate. Include the one-off upload and build. Say that the existing budget alert only sends warnings and does not cap spending.
- [ ] **Step 5:** Commit `build(crowding): job image and cost estimate`. **Send the user the estimate, then stop.** Do not create, build or change anything in the cloud until they approve it. If they decline, keep everything local and tell them January can't be a full live month.

### Task 14: Private storage and January's forecast. **ONLY AFTER TASK 13 IS APPROVED**

**Files:** Modify `docs/crowding.md` (the exact commands, results and recovery steps).

- [ ] **Step 1:** Save the existing bucket's IAM and settings, and the `transit-ingest` job's settings, so they can be compared later. If Google Cloud sign-in has expired, ask the user to sign in.
- [ ] **Step 2:** Create bucket `gs://cs-163-final-project-tra-f1136-crowding` in us-west1 with uniform access, public access prevention and versioning, **with no lifecycle rule that deletes files and no locked retention policy**. Create the service account `transit-crowding`. On the new bucket only, grant it:
  - `roles/storage.objectViewer` and `roles/storage.objectCreator`
  - `roles/storage.objectUser`, with an IAM condition allowing only `serving/current.json` and `serving/scorecard.json`

  Create no other permissions. The assistant gets access in Task 16.
- [ ] **Step 3:** As that service account, use harmless probe objects to check the permissions. Creating a new object must work. Overwriting or deleting it must return **403**. Replacing each `serving/` file must also work, then be undone. A failure here is the stop condition for a forecast that could be changed. Name the probes `raw/permission-check/<timestamp>`, and list any left behind in the runbook. Do not delete other objects. Impersonation needs a separate permission, so if you don't already have it, run this check as a temporary Cloud Run job using the service account. Remove that job afterwards.
- [ ] **Step 4:** Check that the pushed commit has been reviewed, then build and push the image, tagged with that commit. Deploy it by digest as Cloud Run job `transit-crowding` (us-west2, no retries, sized from Task 13). **Add no schedule or alert yet.** Upload the raw files with `crowding.upload`, then run a dry run.
- [ ] **Step 5:** Confirm the November file is included. Run the job, then check all of these:
  - January's month-ahead forecast, its baseline and its manifest exist
  - Its cutoff is 2026-11-30
  - Every hash matches
  - GCS `time_created` for **every** file is before 2027-01-01 00:00 Pacific
  - The job can't change those files
  - The serving files are private

  If the November file is late or a check fails, don't weaken the check. Tell the user that February is the new target. Any part of January that qualifies as live can still count, shown as partial coverage.
- [ ] **Step 6:** Compare the existing bucket and job with Step 1. They must be unchanged. Commit `docs(crowding): private forecast runbook` and report the saved forecast's ID, creation time and cutoff.
- [ ] **Step 7:** **Ask the user which address and channel to use for alerts, and which schedule.** Create no notification or schedule until they agree. Then check that a test failure and a test late-file warning both arrive. If they don't want automated checks, record that monthly runs and late-file checks are manual. In that case, the failed-run, failed-check and late-file alerts in spec §9 would be missing, so get the user's approval before Task 16.

### Task 15: December replay (early January 2027)

- [ ] **Step 1:** Once the user provides December's file, upload it and run the job. It scores any saved December forecasts by live and backtest days. Until January's file arrives, scores cover 30 of December's 31 days. Never edit existing scores.
- [ ] **Step 2:** Run `crowding.evaluate replay --target 2026-12 --cutoff 2026-10-31` with the unchanged `configs/crowding_method.json`. Save it under `backtests/` through `archive.py`, score it against the December file (30 of 31 days until the last day is completed), and update the scorecard. It must say **Backtest** everywhere.
- [ ] **Step 3:** Add the result to `docs/crowding-results.md`, whether good or bad, and commit `results(crowding): December 2026 backtest`. Don't change the method because of one month. Explain how any change would go through the spec's challenger rules.

### Task 16: Preview, approval and release. **APPROVAL NEEDED**

- [ ] **Step 1:** Merge the current `main` into the feature branch and fix any conflicts. Check that all spec §12 items have evidence. Run all three test suites, the JS checks and the artifact hash checks on a clean `git archive` of the **pushed** commit. Run the code-reviewer on the whole branch, and fix any critical or important problems.
- [ ] **Step 2:** Give the assistant's service account read access **only to `serving/`**, using an IAM condition on the new bucket. Check that it can read `serving/current.json` but gets 403 for `forecasts/`. Then deploy the assistant by digest with `--no-traffic --tag crowding --update-env-vars CROWDING_SOURCE=gs://cs-163-final-project-tra-f1136-crowding`. **Never use `--set-env-vars` or `--set-secrets`.** Check that the live revision still gets all the traffic.
- [ ] **Step 3:** Check latency on the tagged URL, with a refresh running, using `eval/assistant_eval.py` (at most 8 requests, within the hourly limit). It must meet every target. Publish a **temporary Firebase preview channel** whose panel uses the tagged URL, not the live one. Its web address isn't in `ALLOWED_ORIGINS`, so set `EXTRA_ORIGIN` (Task 9) to that exact address on the tagged revision only. Redeploy the tag with no traffic, then repeat Task 10's browser checks on the preview.
- [ ] **Step 4:** **Send the user the preview link and stop.** Include the benchmark and December results, latency, cost, privacy and the limits of the data. Explain that approval also covers automatic monthly forecast and score updates, good or bad, but not changes to the method, wording or rules. Without explicit approval, do not merge, send live traffic to the new revision or deploy the site.
- [ ] **Step 5:** After approval, open a PR, wait for CI to pass, and merge it. Build from the merged commit and deploy the assistant first **with `--remove-env-vars EXTRA_ORIGIN`**. Check it on a no-traffic tag, then send it live traffic. Deploy both site hosts from a clean copy of `main`. Check labels, trips without a label, the scorecard and the trip order on both hosts. To turn crowding off, use `--update-env-vars CROWDING_SOURCE=` and send traffic to the new revision. This also hides the scorecard, so tell the user if you do it. Saved forecasts and scores stay in the bucket. Remove the preview channel and the test tag, and commit the finished runbook through the same review process.

---

## Each month after release

1. The user downloads the new file, ideally by the 6th and no later than the 10th. The operator uploads it and runs the job, unless an approved schedule does that.
2. The job scores the saved forecasts, refits the approved method, saves new forecasts and updates the public tables and scorecard. A bad score is published without waiting for approval.
3. Before each live forecast, check that its schedule was published before the forecast will be created and covers its target days. If not, ask the user before saving anything. A new network needs review, a new image, a new saved network with each forecast, and a note on the scorecard. Do not change the trip model to match it. Update the network hash in `crowding_method.json`, and keep the old hash and its reports in that file's history.
4. Change the model, features, look-back or thresholds only after a challenger passes the 5% and 8-of-12 rules against the current method over 12 months, passes a fresh test, and is approved by the user. Refreshed forecasts need their own test, a baseline with the same cutoff, realistic file-arrival dates and the user's approval before riders see them.

## Spec coverage

| Spec | Tasks |
| --- | --- |
| §5 Data | 1, 2, 8, 11, 14 |
| §6 Method and forecast types | 3, 4, 5, 8, 11 |
| §7 Evaluation | 6, 7, 12, and "Each month after release" |
| §8 Label | 7, 9, 10 |
| §9 Saved forecasts, alerts, cost | 8, 13, 14, 15 |
| §10 Assistant and scorecard | 8, 9, 10, 16 |
| §11 Stop points | 11-16 |
| §12 Acceptance checks | Each task's tests, with Task 16 Step 1 checking all of them |
