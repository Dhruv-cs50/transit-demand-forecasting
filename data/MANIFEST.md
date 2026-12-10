# Input data manifest

The raw BART ridership data is **not in git** (`data/raw/` is gitignored, and
the workbooks are large). It also cannot be re-fetched automatically: bart.gov
sits behind a Cloudflare bot challenge and answers automated requests with
HTTP 403. See
[`machine_learning_files/bart_od_from_xlsx.py`](../machine_learning_files/bart_od_from_xlsx.py).

This manifest exists so anyone can confirm they hold the same inputs that
produced the published numbers.

## Committed feature store

`data/processed/feature_store.parquet` **is in git** (the rest of
`data/processed/` is not). `Dockerfile.api` bakes it into the serving image, and
without it neither the image nor the API can be built from a clean clone.

| File | Rows | Months | SHA-256 |
|---|---|---|---|
| `feature_store.parquet` | 3,000 (50 stations × 60 months) | 2019-01 → 2025-12, no 2020–21 | `6cde32d4b0d475e565d66bc141e9d534d1415a20c4bd1dbf125cdcaf1e9ee05a` |

Built from the 60 workbooks plus the weather and events archives listed under
[Covariate archives](#covariate-archives), with the code at the commit that last
changed this file. A rebuild from the same inputs gives the same bytes in the
environment that built it: Python 3.14.0, pandas 3.0.6, numpy 2.5.4, pyarrow
26.0.0 (pinned in `uv.lock` and `requirements-lock.txt`). Other library versions can write different bytes, so outside that environment
compare values (`pandas.testing.assert_frame_equal`), not the hash. Its
`ridership` column is identical, row for row, to the stores behind the
published leaderboard; SARIMA trained on it through `val_end` scores the
published 3.21% WAPE (`tests/test_api.py` checks this). Rebuilding with the steps
below overwrites it — commit the result only when the change is intended.

Rebuilt on 2026-10-28 (S8-15) with the covariate zero-fill guard (`c7fbad1`), from
the same raw files; before it the store hashed to `aa02436d…`. `ridership`, the
keys and every other column are exactly equal to that store. Only the event
columns change: 400 cells each in `is_game_day`, `is_sharks_game`, `is_playoff` and
`hours_to_event` (below), and the three flags are now pandas nullable `boolean`.

Weather covers every store month, 2019 and 2022–2025, with no gaps. It is
observed weather, so for the Jul–Dec 2025 test window it is hindsight, not a
forecast.

The events archive starts on 2019-09-17, so it misses the Sharks' 2018–19
home games: the regular season through April 2019 and the playoff games that
ran into May 2019. The archive vouches for months from Sep 2019 on, so the
store's eight 2019 months before it, Jan–Aug, are unknown, not months without a
game: `is_game_day`, `is_sharks_game` and `is_playoff` are `<NA>` and
`hours_to_event` is NaN (400 station-months). Jun–Aug are off-season, but the
archive cannot say so. A month an archive covers with no game stays false / 0.0.
A month counts as covered when it lies inside the span from the month of a
file's first event to the end date in its name (`events_{start}_{end}.parquet`).
From Sep 2019 on, game days mark
Jan–Apr and Sep–Dec, 8 store months a year: 1,800 of the 3,000 station-months
have `is_game_day` true. (The archive flags no playoff games; the Sharks made no
playoffs in 2022–2025.)

No ranked model reads these columns: SARIMA, Prophet and SeasonalNaive are
univariate, and the Chronos-1 zero-shot path falls back to univariate.

## Cloud serving store

The live API serves a second feature store, built in Google Cloud by the `transit-ingest` job from the
inputs in `gs://cs-163-final-project-tra-f1136-transit-data/raw/` (see
[`docs/DATA_PIPELINE.md`](../docs/DATA_PIPELINE.md#cloud-ingest-job) and
[`docs/cloud-ingestion-design.md`](../docs/cloud-ingestion-design.md)). It is **not** the committed store
above and does not hash to it.

| | Committed store | Cloud store (first run) |
|---|---|---|
| Location | `data/processed/feature_store.parquet` (git) | `processed/runs/20261028T084556Z-5e1329/feature_store.parquet` (bucket) |
| SHA-256 | `6cde32d4b0d475e565d66bc141e9d534d1415a20c4bd1dbf125cdcaf1e9ee05a` | `f19f60511715f58c0205701f6ab3229498a9de7715092909794ee79a079f052d` |
| Built with | Python 3.14.0, pandas 3.0.6 | Python 3.11, pandas 2.2.0 (the `transit-ingest` image) |
| Read by | leaderboard, `benchmarks.py`, website export; baked into the API image as its fallback | the API, when `SERVING_STORE_DIR` is set |

What the publish gate guarantees about the cloud store (all must pass; the run's `gate.json` records each, and
the first run's passed all 10, including a 3.21% SARIMA backtest at `as_of=2025-06-30`):
every key of the committed store is present with `ridership` **exactly** equal, covariates agree within
relative tolerance `1e-9`, the 50 stations are in every month, no month already served has gone, and no month is
later than the last closed month. The bytes differ; the values the API's forecasts read (`ridership`) do not.
On 2026-10-28 `/health` reported `store_last_month` 2025-12-01, the same last month as the committed store.

Inputs. `raw/` held 22 objects on 2026-10-28: the 20 inputs the committed store was built from — the 2019, 2022, 2023
and 2024 BART zips, the twelve 2025 workbooks as loose `Ridership_2025MM.xlsx` files (the 2025 zip above holds the
same months but was not available to upload), and the four weather/events archives listed under
[Covariate archives](#covariate-archives) — each pinned to a sha256 in `configs/ingest.yaml`, plus two files the job
fetched, `weather_all_stations_2026-01-01_2026-09-30.parquet` and `events_2026-01-01_2026-09-30.parquet`. The
fetched files are not pinned, and no forecast reads them: a 2026 month enters the store only through a BART
workbook, and none has been uploaded (bart.gov blocks automated downloads; uploads are by hand to `raw/bart/`).

Each run directory also holds a `manifest.json` with the git SHA of the image, every input's generation and sha256,
the store's sha256 and months, and the gate results; `processed/serving.json` names the run the API serves.
Run directories are written once; the bucket keeps noncurrent versions of overwritten objects for 30 days.

## Source archives

Retrieved by hand from bart.gov on **2026-10-21** (browser session; a human
request clears the bot challenge).

| Archive | Workbooks | SHA-256 |
|---|---|---|
| `Ridership Report 2019.zip` | 12 | `599465433bb1f5c28503fe36d4345ae5d3820e7d1fd34aea287e2d961b2b6c92` |
| `BART Ridership 2022.zip` | 12 | `5c8b402b1614843634c5e8eba86b87e1e168582649481f690ea4726d1ffa930f` |
| `Ridership 2023 (2).zip` | 12 | `a90b928f6c84ddbde3f9555f6d23f7b8ace54665003947ab49bd1838a4ea3cce` |
| `Ridership 2024.zip` | 12 | `b4b66414acda2ea6ce26ba68d3bd2f048cc158d3936c3c17cdbd026bf047a666` |
| `Ridership 2025 (1).zip` | 12 | `247fb1502bbdbe6dd5e609f421f7bdce5fbeb51143d589de59a009d50127d200` |

**60 monthly workbooks**, named `Ridership_YYYYMM.xlsx`, covering
**2019-01 → 2025-12**.

**2020 and 2021 are absent** — BART did not publish OD workbooks for those
years in this series. The feature store therefore jumps 2019 → 2022 across a
~2.9x ridership collapse, which is why `configs/model.yaml` sets
`train_start: 2022-01-01`: training across that discontinuity is what made the
Prophet baseline diverge.

Verify your copies with:

```bash
shasum -a 256 "Ridership Report 2019.zip" "BART Ridership 2022.zip" \
              "Ridership 2023 (2).zip" "Ridership 2024.zip" \
              "Ridership 2025 (1).zip"
```

### 2026 workbooks (scoring and the live API)

Eleven loose workbooks, Jan–Nov 2026, downloaded through a web browser from
<https://www.bart.gov/about/reports/ridership> on **2026-12-09** (by Claude, at my
request; bart.gov blocks scripted downloads with HTTP 403), after the
Jan–Jun 2026 forecast was frozen. Keep them in `data/raw/bart/` (gitignored).
They are used for two things:

- Jan–Jun score that frozen forecast (`scripts/score_frozen_2026.py`, result in
  `docs/frozen_2026_score.json`).
- All eleven were uploaded to the cloud bucket's `raw/bart/` on 2026-12-09 and
  the ingest job published them (run `20261209T214347Z-708184`), so the **live
  API's** store runs through 2026-11 (`docs/deployment.md`).

They are **not** in the committed `feature_store.parquet`, so the leaderboard,
the website charts and every other published number still use data through
2025-12. `data/actuals_2026.csv` holds their station-month `ridership` (Total
Trips, the store's target; 550 rows, each with its workbook's sha256), written
by `uv run python scripts/score_frozen_2026.py --write-actuals-csv`, so the
2026 scoring runs without the workbooks. Its values equal the live store's
2026 rows exactly.

| File | Source | Downloaded | SHA-256 |
|---|---|---|---|
| `Ridership_202601.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `b19e0ba6749443d7a0446598f1c1cd38d4a11ba1517801bdc8852365b2a8d85b` |
| `Ridership_202602.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `3c7c624b0428bdb8a356a97aedb913ba77d57e1384b6861e836b69996e78e227` |
| `Ridership_202603.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `3250b95f05712866f14abe3daf18965ac8ee436525bec28fcd3388c78e3d2f67` |
| `Ridership_202604.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `2918b043d0a67e22bb758e2fdc62657013d5e64121185795b04de7ae2d8cf5e3` |
| `Ridership_202605.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `3c4da3eb634da836f766913a3a66631d1a6122e9d3903cd303fffba789abecba` |
| `Ridership_202606.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `051ff82597c249ceddb860e9be9e2d7bfabffbcdac9641923005f85977913051` |
| `Ridership_202607.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `378fbd4ae0e3245f4993ccdfdb6f72dae18ca1f1dd8ba24408bc2bfea82c3435` |
| `Ridership_202608.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `d741b866d19eb26e33501a9bdaa644a291dee9505534fe7c9b0db6b44cbab2eb` |
| `Ridership_202609.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `f696faf9f8f4d5a6967c118b2c3580796208c4e40756dabc80a3dd2e82b4d465` |
| `Ridership_202610.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `57653a205872d20dda3aa4784100fb999958aa0cc92d7376c8029c714fcaf2e9` |
| `Ridership_202611.xlsx` | https://www.bart.gov/about/reports/ridership | 2026-12-09 | `5eebc7439724ca38667d01ee57ae9c756b468bb69f152fa7c8149be48ee0275b` |

Checked on 2026-12-09: same layout as 2024–2025 (sheets `Total Trips`,
`Average Weekday`, `Average Saturday`, `Average Sunday`; codes on row 4), the
same 50 station codes, no new or renamed station. Each station's `ridership`
equals BART's own `Grand Total` row, and the 50 stations sum to the workbook's
system total. The pipeline code reproduces the committed store's Jul–Dec 2025
values exactly from the 2025 workbooks. In `Ridership_202605.xlsx` (72 KB
against about 81 KB for the others) the three `Average` sheets leave some
origin–destination cells blank; `Total Trips`, the target, is complete (2,500
cells). The day-type identity ratio for 2026 is 1.000 in March and April and
1.011–1.048 in the months with a weekday holiday, the same pattern as 2024–2025.

Jul–Nov 2026, checked on 2026-12-09 the same way: the same sheets, header row
and 50 station codes, no blank `Total Trips` cell, and each station's
`ridership` equals the `Grand Total` row; each month's 50 stations sum to the
workbook's system total (Jul 5,490,531; Aug 5,621,355; Sep 5,759,104;
Oct 6,143,163; Nov 4,963,669).

## Workbook format

Two vintages, both handled:

| | 2019–2023 | 2024–2025 |
|---|---|---|
| Sheet names | `Total Trips OD`, `Avg Weekday OD`, `Avg Saturday OD`, `Avg Sunday OD` | `Total Trips`, `Average Weekday`, `Average Saturday`, `Average Sunday` |
| Station-code header | row 1 | row 4 |

Rows are exit stations, columns entry stations, cells are riders. Station codes
are two letters, plus the numeric `12`, `16`, `19`, `24` (12th St, 16th St
Mission, 19th St, 24th St Mission) — **50 stations** throughout.
`machine_learning_files/bart_stations.py` maps each code to its station name.

## Verified sheet semantics

The three `Avg` sheets give average riders on a single day of that type;
`Total Trips` is the month's actual count. Confirmed against BART's own
identity rather than assumed from the labels:

```
avg_weekday x n_weekdays + avg_sat x n_saturdays + avg_sun x n_sundays  ==  total_trips
```

Ratio = left side / right side, summed over all stations, with n_weekdays
counting every Monday–Friday of the month (holidays included). Rechecked from
the five archives above on 2026-12-09:

| Years | Months | Identity ratio |
|---|---|---|
| 2019 | 12 | median 1.0276, max 1.0783 (Dec); 1.0000 in the 4 months with no weekday federal holiday |
| 2022–2023 | 24 | **1.0000 in every month** |
| 2024–2025 | 24 | median 1.0199, max 1.0664 (Dec 2025); 1.0000 in 5 of the 6 months with no weekday federal holiday (Aug 2025: 1.0009) |

(Taken as one 2019–2023 group: median 1.0000, max 1.0783.)

**Why 2019 and 2024–2025 run high is not explained.** Holidays are one
possible cause: the excess shows up only in months that contain a weekday
federal holiday (`pandas` `USFederalHolidayCalendar`), and counting each such
holiday as a Sunday instead of a weekday brings those months, December aside,
to between 0.977 and 1.017. But that recount does not reach 1.0000, December
stays high (1.047, 1.039, 1.044 for 2019, 2024, 2025), and the same recount
pushes 2022–2023 down to about 0.95–0.98.
Another possibility is a change in how the workbooks classify day types (which
days each average covers): the 2022–2023 workbooks behave differently from both
2019 and 2024–2025. Neither has been confirmed with BART. The forecast target
does not depend on it: `ridership` comes from `Total Trips`, not the averages.

**`ridership` in the feature store is the `Total Trips` block summed over
destinations, keyed on the entry station** — i.e. monthly boardings. See
`load_bart()` in
[`machine_learning_files/merge_pipeline.py`](../machine_learning_files/merge_pipeline.py).

## Covariate archives

The store's weather and event columns come from four raw files, also not in
git. Put them under `data/raw/weather/` and `data/raw/events/` before
rebuilding. (Byte-identical copies of the two `events_*.parquet` files are committed in
`transit_eda/events/` for the EDA notebook; nothing in the pipeline reads that folder.)
`merge_pipeline.py` reads every `weather_all_stations_*.parquet` and `events_*.parquet` there. With any of them missing, the rebuild still runs,
but the weather columns and the event columns come out NaN (`<NA>` for the flags)
for the missing years, and the bytes differ from the committed store. It also reads
the newest `weather_forecast_*.parquet` (a 7-day-ahead forecast). There is none
in the folder the committed store was built from, and holding one changes the
store. Both sources are free and need no key. The 2024–2025 files were fetched
on 2026-10-24.

| File | Contents | SHA-256 |
|---|---|---|
| `weather_all_stations_2019-01-01_2023-12-31.parquet` | Open-Meteo hourly weather, 2019–2023, 306,768 rows (`fetch_weather_openmeteo.py`) | `3ae3ce7280077bc6b05ef6f2d9b65310d2c44574f6f9a957d6f8474a9f83a4a9` |
| `weather_all_stations_2024-01-01_2025-12-31.parquet` | Open-Meteo hourly weather (archive API), 2024–2025, 122,808 rows | `c60b28184932a21d734b7f03536c5f0cb7afd957ac5d177c77d0c157f80ce72e` |
| `events_2019-01-01_2023-12-31.parquet` | 174 San Jose Sharks home games at SAP Center, Sep 2019 → Dec 2023 (Jan–May 2019 missing, see above), from the NHL API (`fetch_events.py`) | `23748ca287ec18900a44b0cc6b1ad5dcc392a15afe140f5bd7b1bb3637c8ca27` |
| `events_2024-01-01_2025-12-31.parquet` | 93 Sharks home games, Jan 2024 → Dec 2025, from the NHL API | `4c8203738470dc1dcf417a368726530f06338241a336f08619c6c057c0e87c08` |

### How the archives were fetched

Also gitignored, under `data/raw/weather/` and `data/raw/events/`. `merge_pipeline.py` loads
every `weather_all_stations_*.parquet` and every `events_*.parquet`, so the two date ranges below
are read together; they do not overlap.

| Range | Fetched | Command |
|---|---|---|
| 2019-01-01 → 2023-12-31 | before this manifest (file dates 2026-05-07) | `fetch_weather_openmeteo.py` / `fetch_events.py` defaults of that time |
| 2024-01-01 → 2025-12-31 | **2026-10-24T11:06:49Z** | `fetch_weather_openmeteo.py --start 2024-01-01 --end 2025-12-31`, `fetch_events.py --start 2024-01-01 --end 2025-12-31` |

Weather: Open-Meteo archive API, hourly, 7 locations (`configs/sources.yaml`
`weather.station_coords`), no key. 2024–25: 17,544 hourly rows per location (731 days × 24), no
missing values; same columns and dtypes as the 2019–2023 file. Events: San Jose Sharks home games
from the NHL API (`api-web.nhle.com`), no key. 2019–2023: 174 games (163 regular season, 11
preseason); 2024–25: 93 games (86 regular season, 7 preseason). Ticketmaster (concerts, other
venues) needs a key, which this project does not have, so no other events are in either archive.

The per-location `weather_<location>_<range>.parquet` files are the fetcher's intermediate
outputs; the pipeline reads only the `weather_all_stations_*` files. Open-Meteo's archive is a
reanalysis that can be revised, so a re-fetch may not match these hashes byte for byte.

## Rebuilding

```bash
python machine_learning_files/bart_od_from_xlsx.py --zips /path/to/*.zip   # or --dir /path/to/workbooks
python machine_learning_files/merge_pipeline.py
python Processing/feature_engineering.py
```

Produces 60 monthly parquets → 3,000 station-month rows (60 x 50).

`legacy/bart_od_from_csv.py` is a retired fallback that built months from
`transit_eda/data/bart_clean.csv` (removed from the snapshot on 2026-12-08; see
`data/README.md`). That CSV contains only the three `Avg` sheets, so it
**cannot** define the `Total Trips` target; `load_bart()` raises if any month
lacks exactly one Total block.

## Other sources

| Source | Key needed | Notes |
|---|---|---|
| Open-Meteo weather | none | `fetch_weather_openmeteo.py`; 7 station locations, hourly; archived 2019–2025 (above) |
| NHL schedule (Sharks) | none | `fetch_events.py`; home games at SAP Center, archived Sep 2019 → Dec 2025 (above) |
| Ticketmaster events | free Ticketmaster key | not set, so `fetch_events.py` skips it; no concerts or other venues in the store |
| 511 SF Bay transit | free 511 key | **not used**: `load_transit()` in `merge_pipeline.py` reads BART only, and its docstring marks where 511 data would plug in |
