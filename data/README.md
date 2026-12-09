# Data storage and credential plan

This plan covers what data the project uses, what is committed, where everything else is
stored, how to get it, and how credentials are kept out of Git. The input files and their
checksums are listed in [MANIFEST.md](MANIFEST.md).

## Known data sources

| Source | What it is | Access |
|---|---|---|
| BART "Ridership" origin-destination workbooks (bart.gov) | Monthly trips between every pair of the 50 stations; the "Total Trips" sheet is the target | Confirmed, by manual browser download. bart.gov returns HTTP 403 to scripts, so it is never scraped. |
| Caltrain board reports | Monthly average weekday ridership, typed into `caltrain/awr_monthly.csv` with a source for every value | Public; see [caltrain/MANIFEST.md](caltrain/MANIFEST.md) |
| Open-Meteo archive | Hourly weather, aggregated to months (covariate experiment only) | Public, no key |
| NHL schedule API | San Jose Sharks home games (covariate experiment only) | Public, no key |

The unit of observation is a **station-month**: the trips entering one BART station in one
month.

## What may be committed to Git

- Small, derived tables that the code and the website need to run from a clean clone:
  `processed/feature_store.parquet` (about 60 KB, 3,000 rows) and
  `processed/caltrain_store.parquet`.
- The small Caltrain CSVs in `caltrain/`, which are transcribed from public reports.
- Manifests with file names, sources and SHA-256 checksums.
- The website's exported JSON in `website/data/`.

### Legacy CSVs in `transit_eda/data/`

These CSVs were committed early in the project, before the plan above existed. They stay in place
so older code and history still resolve. None of them feeds the feature store, the models, the API
or the website.

| File | Size | What it is | Read by |
|---|---:|---|---|
| `bart_clean.csv` | 11 MB | BART origin-destination rows (`year, month, day_type, origin, destination, riders`), 2019 and 2022–2024; only the Weekday, Saturday and Sunday average sheets, so it cannot give the Total Trips target | `machine_learning_files/bart_od_from_csv.py`, a fallback loader; see [MANIFEST.md](MANIFEST.md) |
| `bart_combined.csv` | 10 MB | The same columns for 2019 and 2022–2023, plus a `Total` day type | nothing in the current code |
| `vta_yearly_clean.csv` | 116 KB | VTA boardings by route, line type and day of week, 2006–2017 | nothing in the current code |
| `vta/Ridership_by_Route_Cumulative_Yearly.csv` | 124 KB | The raw VTA yearly table | `transit_eda/legacy/eda_complete.py` |
| `vta/Bus_Light_Rail_Ridership_Averages_by_Route.csv` | 172 KB | Raw VTA weekday averages by route, monthly columns from July 2005 | `transit_eda/legacy/eda_complete.py` |

The legacy script and why its target differs are described in
[`transit_eda/legacy/README.md`](../transit_eda/legacy/README.md).

## What is never committed

- **Raw BART workbooks:** they're large and can't be re-downloaded by a script. They go in
  `data/raw/`, which is ignored by Git.
- **Credentials:** API keys, tokens, passwords, private keys, service-account files and
  `.env` files. `.gitignore` excludes `.env`, and the project's keys are kept in Google Secret
  Manager.
- **Local environments and generated outputs:** `.venv/`, model outputs and evaluation
  outputs.

## Where raw and large data are stored

The raw files are in a private Google Cloud Storage bucket in the project's Google Cloud
project, under `raw/`. Only the project's service accounts and the project owner can read it.
Nothing in it is public.

## How an authorized member gets the data

1. Ask the project owner (Dhruv Punit Shah) for read access to the bucket. Access is given
   per person, never through a shared key.
2. Copy the files into `data/raw/` with `gcloud storage cp`.
3. Check each file's SHA-256 against [MANIFEST.md](MANIFEST.md) before using it.

Alternatively, download the same workbooks from bart.gov in a browser and check them against
the manifest.

## What is regenerated instead of committed

These outputs are rebuilt from the committed tables with the commands in the
[README](../README.md#quick-start):

- model forecasts (`models/*/outputs/`)
- the benchmark and evaluation outputs (`evaluation/outputs/`)
- the enriched feature store and its splits

## If a secret is committed

Tell the instructor straight away, then revoke or rotate the key in the service that issued
it. Deleting the file in a later commit doesn't remove the secret from Git history.

**Open item (2026-12-05):** the history contains two Google API keys. One is the browser key
in `website/transit-demo.html`, which the Google Maps page needs. Their restrictions
(allowed websites and APIs) still need to be checked in Google Cloud. Any key that isn't
restricted to this project's site and the APIs it uses will be restricted or replaced.
