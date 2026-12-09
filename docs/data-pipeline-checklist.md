# Data pipeline checklist: BART station-month ridership

**Project:** Bay Area Transit Demand Forecasting (CS 163, Fall 2026). **Owner:** Dhruv Punit Shah.
This document covers the first pipeline slice: BART's monthly ridership workbooks, turned into
one table of monthly trips per station.

## 1. Source and output

| Item | Details |
|---|---|
| **Starting files** | BART's monthly workbooks `Ridership_YYYYMM.xlsx`, delivered inside one zip per year |
| **Source and version** | Downloaded by hand from bart.gov's ridership reports page (bart.gov returns HTTP 403 to scripts, so it's never scraped). Each zip is identified by its SHA-256, listed in [data/MANIFEST.md](../data/MANIFEST.md) and pinned in `configs/ingest.yaml`. Years: 2019 and 2022-2025. BART didn't publish 2020-21 in this series. |
| **One source row** | One exit station in one sheet. Columns are entry stations, cells are riders. Each workbook has four sheets: Total Trips, and averages for a weekday, Saturday and Sunday. |
| **First question needing prepared data** | A baseline forecast (seasonal naive: the same month last year) of each station's monthly trips, scored on held-out months |
| **Smallest useful output** | `data/processed/feature_store.parquet`: one row per **station-month** |
| **Output key** | `(station_id, period)`. 50 stations × 60 months = 3,000 rows. |
| **Constraints** | Downloads are manual. Raw workbooks are large and can't be re-downloaded by a script, so they aren't in Git. The data is public and has no personal information. |

The received files are never edited. Each conversion is saved as a new data state:

1. **Raw zips:** `data/raw/`, not in Git.
2. **Month files:** `data/raw/transit/bart/bart_od_YYYY_MM.parquet`, with all four sheets
   (`machine_learning_files/bart_od_from_xlsx.py`).
3. **Feature store:** `data/processed/feature_store.parquet`, in Git
   (`machine_learning_files/merge_pipeline.py`).

## 2. Preparation rules

These are the rules the code applies, and why each one fits the question.

| Rule | What the code does | Why |
|---|---|---|
| **Two workbook formats** | 2019-2023 files have station codes in row 1. 2024-2025 files have them in row 4, with different sheet names. Both are read explicitly. | Reading the wrong header row returns zero rows, which an earlier loader did without raising an error. |
| **Station codes** | Two-letter codes plus `12`, `16`, `19` and `24` map to names through `bart_stations.py`. There are exactly 50 stations. | One table of station codes for every step |
| **Target** | Keep only the **Total Trips** sheet. Sum riders over destinations, keyed on the **entry** station. This gives monthly trips starting at each station. | The average-day sheets aren't monthly totals. An earlier version summed them and understated trips 20-39 times. |
| **Sheet check** | BART's identity, weekday average × weekdays + Saturday average × Saturdays + Sunday average × Sundays = total, checked when the sources were reviewed and rechecked on 2026-12-09: exact in every 2022-2023 month; 2019 and 2024-2025 run high (median 1.0199 for 2024-2025) in months with a weekday holiday, for a reason not yet explained (holidays or a change in how day types are classified). It's recorded in `data/MANIFEST.md`, not checked automatically. | Confirms what each sheet means instead of assuming it |
| **Missing years** | 2020 and 2021 aren't filled in. Models start in January 2022. | Ridership fell about 2.9 times between 2019 and 2022, so training across the gap would mix two different patterns. |
| **Zero riders** | Berryessa (`BE`) and Milpitas (`ML`) have 0 trips in 2019, because they hadn't opened yet. These 24 rows stay as real zeros, not missing values. | They come before the training window and are true zeros. |
| **Repeated months** | Only `bart_od_YYYY_MM.parquet` files are read. Every month must have exactly one Total Trips sheet, or the run stops. | A combined file was once read alongside the monthly files and doubled ridership. |
| **Joins** | Weather and events are joined many-to-one, by month (and by location for weather). | Every station-month gets one weather and event value. |
| **Unknown events** | Months before the events archive starts (January-August 2019) are marked unknown (`<NA>`), not "no game". That's 400 rows. | No ranked model uses these columns, and a missing archive isn't proof there was no game. |

## 3. Checks and what happens when they fail

| Check | Where | If it fails |
|---|---|---|
| Each input file's SHA-256 matches its pin | `configs/ingest.yaml` (cloud job) | **Stop** before building anything |
| Every month has exactly one Total Trips sheet | `merge_pipeline.load_bart()` | **Stop** with the months named |
| Files without a `day_type` column (old format) | `merge_pipeline.load_bart()` | **Stop**, and say how to rebuild |
| 50 stations in every month, with no extras | publish check (`ingest_gate.py`) | **Stop**, and publish nothing |
| No duplicate `(station_id, period)` keys | publish check | **Stop** |
| Ridership equals the committed store exactly for every existing key | publish check | **Stop**: past data can't change without a review |
| No served month disappears, and no month is later than the last closed month | publish check | **Stop** |
| Station table matches the store | `bart_stations.py --check` (runs in CI) | CI fails |
| Required columns are present | publish check | **Stop** |

**Quarantine:** none today. Any failed check stops the run, and the last good version stays
in use. A separate file for setting aside rejected rows is a possible next step (board issue
S2-4).

**Row counts:** 60 months × 50 stations = 3,000 rows in and out. The only rows removed are the
average-day sheets, which this target doesn't use. A summary of rows removed for each reason
would make that visible (board issue S2-4).

## 4. Evaluation boundary

- **Split:** by **time**, because the task is forecasting future months.
  - **Training:** January 2022 to December 2024 (36 months).
  - **Validation:** January to June 2025.
  - **Test:** July to December 2025, six months matching the six-month forecast horizon.
  - Set in `configs/model.yaml`.
- **What the test months stand for:** the six months after the last data a model sees, scored at
  all 50 stations.
- **Steps that learn from data**, and where they're fitted:
  - Model parameters (SARIMA, Prophet) are fitted on training data only. Seasonal naive learns
    nothing.
  - Interval calibration is fitted on data up to June 2025 only.
  - The SARIMA order and Prophet's yearly setting were chosen by looking at July-December 2024,
    so those six months aren't treated as a clean test.
  - There's no imputation, scaling or feature selection.

## 5. Making the slice repeatable

- **Can stay in notebooks:** the exploratory checks in `transit_eda/`.
- **Already in scripts:** `bart_od_from_xlsx.py`, `merge_pipeline.py` and
  `Processing/feature_engineering.py`.
- **Command from a fresh checkout:**

```bash
uv sync
uv run python machine_learning_files/bart_od_from_xlsx.py --zips /path/to/*.zip
uv run python machine_learning_files/merge_pipeline.py
```

- **Needs:** the raw zips (see [data/README.md](../data/README.md) for access), plus
  `configs/sources.yaml` and `configs/model.yaml`.
- **Safe test data:** the publish-check tests (`tests/test_ingest_gate.py`) use the committed store
  plus made-up changes. Each test changes one ridership cell, drops a station-month, adds a
  station, duplicates a key, or adds a month that isn't over yet. The rebuild checks against the
  hashes in `data/MANIFEST.md`.
- **Implementer:** Dhruv Punit Shah. **Review:** a pull request with a written self-review, plus a
  classmate or the instructor.

## 6. Data dictionary (first slice)

| Field | Type | Meaning | Missing values |
|---|---|---|---|
| `station_id` | text | BART two-letter station code, or `12`/`16`/`19`/`24` | Never |
| `station_name` | text | Station name from `bart_stations.py` | Never |
| `period` | date | First day of the month | Never |
| `timestamp` | date | Same month, used by the models | Never |
| `ridership` | number | Trips **entering** the station that month (Total Trips sheet, summed over destinations) | Never. 0 only before a station opened. |
| `ridership_daily_est` | number | `ridership` divided by 22, a fixed approximate number of weekdays (not the month's actual days); used only by the website export | Never |
| `agency_id`, `transit_mode` | text | The agency (BART) and mode (rail) | Never |
| `temp_f`, `precip_mm`, `precip_in`, `windspeed_mph`, `cloud_cover_pct`, `humidity_pct`, `weather_code`, `is_raining` | number | Open-Meteo weather, averaged over the month (covariate experiment only) | None for the store's months |
| `is_game_day`, `is_sharks_game`, `is_playoff` | true/false | San Jose Sharks home games that month (covariate experiment only) | `<NA>` for January-August 2019 (400 rows) |
| `hours_to_event` | number | Event timing feature; 0 in months with no game | `NaN` only for months the event records don't cover |
| `game_start_hour` | number | Start hour of a game | Missing in months with no game, or the event records don't cover |
| `month`, `week_of_year`, `day_of_week`, `hour_of_day`, `is_weekend`, `is_holiday` | calendar | Calendar fields made from `period` | Never |

The ranked models use only `station_id`, `period` and `ridership`.

## 7. Sprint 2 board issues (this slice)

| ID | Issue | Evidence it's done | Owner | Depends on |
|---|---|---|---|---|
| S2-1 | Confirm the raw data snapshot | Zip hashes match `data/MANIFEST.md` | Dhruv | — |
| S2-2 | Rebuild the store from a fresh checkout | The rebuild matches `feature_store.parquet` (hash `6cde32d4…`) | Dhruv | S2-1 |
| S2-3 | Automate the sheet-meaning check | A test fails if the average-day sheets don't add up to Total Trips (within a set tolerance) | Dhruv | S2-2 |
| S2-4 | Count rows removed for each reason, and set aside rejected rows | Each run writes a count file and a separate file of rejected rows | Dhruv | S2-2 |
| S2-5 | Write and review this checklist and data dictionary | Pull request merged after a written review | Dhruv | — |
| S2-6 | Propose the evaluation split for the EDA class | Section 4, discussed in class | Dhruv | — |

**Data blocker:** BART downloads are manual. **Next action:** download each new month's workbook
in a browser and check it against the manifest before use.
