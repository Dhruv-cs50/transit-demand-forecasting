# Legacy EDA

**The canonical EDA is `transit_eda/notebooks/eda_complete.ipynb`.** It reads the committed
feature store (`data/processed/feature_store.parquet`) and writes the plots the website shows
(`website/data/eda_plots/`). Nothing in this folder feeds the models, the API or the website.

## What is here

| Path | What it is |
|---|---|
| `eda_complete.py` | The first-pass EDA script, kept for the record. |
| `outputs/figures/s*.png` | The eight figures that script wrote (`s1` to `s5`). |
| `data/vta_clean.csv` | The cleaned VTA table that script wrote. |

The figures and the CSV are in the GitHub repository but not in the submission ZIP
(`.gitattributes` leaves `outputs/` and `data/` out of `git archive`): nothing current reads them.

## Why its target differs

The script analyses a different quantity from the project's forecasting target:

- It works on BART *Avg Weekday OD* sheets (average weekday trips per origin-destination pair),
  with self-loops (origin equal to destination) dropped. The feature store's target is monthly
  Network Total Trips per station.
- It reads raw BART `.xlsx` workbooks from `transit_eda/data/bart/<year>/`, which are not in git,
  so it cannot be run from a clean checkout. It also read the two raw VTA CSVs in
  `transit_eda/data/vta/`, which were removed from the snapshot on 2026-12-08 (see
  `data/README.md`).
- Its figures predate the 2022-2025 feature store, so they do not describe the data the models
  were trained on.

## Running it

It is not expected to run from a clean checkout. If you have the raw workbooks, run
`python transit_eda/legacy/eda_complete.py`. Figures and CSVs are written under this folder
only. It no longer touches `transit_eda/data/bart_clean.csv`.

## The CSVs that stayed in `transit_eda/data/`

`transit_eda/data/bart_clean.csv` was originally written by this script and was later read by
the fallback loader `bart_od_from_csv.py`. `bart_combined.csv`, `vta_yearly_clean.csv` and the raw
VTA CSVs stayed beside it. On 2026-12-08 nothing current read any of them: they were removed from
the snapshot and the loader moved to `legacy/`. `data/README.md` lists them and how to recover
them from Git history.
