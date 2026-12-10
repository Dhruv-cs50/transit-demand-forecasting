# Legacy modules

Code that nothing in the current pipeline, API, ingest job, website, tests, CI, Dockerfiles or
Cloud Build files imports or runs. It was moved here (with `git mv`, so `git log --follow` still
shows its history) on 2026-12-08 and is kept for the record. None of it is part of the
reproduction steps in the root README, and it is not expected to run from here: the scripts kept
their original relative imports and paths.

| File | Was | What it is |
| --- | --- | --- |
| `scheduler.py` | `models/baselines/scheduler.py` | Local nightly loop that re-fetched data and re-ran Chronos; replaced by the Cloud Run ingest job (`machine_learning_files/cloud_ingest.py`). |
| `fetch_pems_roads.py` | `models/baselines/fetch_pems_roads.py` | Caltrans PeMS freeway-sensor downloader; road data never entered the feature store. |
| `fetch_511_transit.py` | `machine_learning_files/fetch_511_transit.py` | 511 SF Bay GTFS-RT / stop-observation downloader; needs a 511 key and was never plugged into `merge_pipeline.py`. |
| `fetch_bart_od.py` | `machine_learning_files/fetch_bart_od.py` | bart.gov OD downloader; bart.gov answers scripts with HTTP 403, so `bart_od_from_xlsx.py` converts hand-downloaded workbooks instead. Imports `bart_stations` from its old folder. |
| `bart_od_from_csv.py` | `machine_learning_files/bart_od_from_csv.py` | Fallback loader from `transit_eda/data/bart_clean.csv` (Avg sheets only, so it cannot give the Total Trips target; `merge_pipeline.py` rejects its months). That CSV was removed from the snapshot (see `data/README.md`). Imports `bart_stations` from its old folder. |
| `ablation.py` | `Processing/ablation.py` | Covariate correlation and game-day lift diagnostics on the enriched store; superseded by the pre-registered covariate experiment (`models/baselines/covariate_experiment.py`). |
