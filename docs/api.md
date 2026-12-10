# Forecast API

Live: **https://transit-api-308878596074.us-west2.run.app** (Swagger UI at
[`/docs`](https://transit-api-308878596074.us-west2.run.app/docs)).
Code: `machine_learning_files/api.py`.

The API serves **SARIMA airline (0,1,1)(0,1,1,12)**, the lowest single method
on the leaderboard's test window (the SARIMA–pooled average, added after the
fact, scored 3.12% against its 3.21%). Each `/forecast` fits it for the requested station on demand, with the
same functions `benchmarks.py` scores (`fit_station` / `predict_station` in
`models/baselines/arima.py`).

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health` | Served model, P10/P90 band label, store source, run id, sha256 and last month |
| `GET` | `/stations` | Forecastable station IDs |
| `POST` | `/forecast` | P10/P50/P90 forecasts for one station |
| `GET` | `/docs` | Swagger UI |

## Request

```json
{ "station_id": "EM", "horizon_hours": 6, "as_of": "2025-06-30" }
```

- **`horizon_hours` counts months.** The name predates the monthly target. It
  defaults to 6; a larger request is clamped to 6, and the response's
  `horizon_hours` says how many rows came back, with a `warnings` entry.
- **`as_of`** (optional) is the forecast anchor. The history is the months from
  `data.train_start` (2022-01) that have ended on or before `as_of`: a
  month-end date keeps its own month, a mid-month date leaves it out. Without
  `as_of`, the history runs from Jan 2022 to the store's last month (the store's
  2019 months are never used). Since 2026-12-09 the live store ends in Nov 2026,
  so the default forecast covers Dec 2026 – May 2027; before that it ended in Dec
  2025 and the default covered Jan–Jun 2026.

## What the numbers mean

- `"as_of": "2025-06-30"` reproduces the published Jul–Dec 2025 test forecasts
  exactly; that is where the 3.21% WAPE comes from. The default forecast as it was
  before 2026-12-09, refit through Dec 2025, was frozen and later scored on BART's
  Jan–Jun 2026 workbooks: 4.21% WAPE (`docs/frozen_2026_score.json`,
  `scripts/score_frozen_2026.py`). `"as_of": "2025-12-31"` still returns it.
- P10/P90 are SARIMA's own band (nominal 80%) narrowed around P50 by one width
  factor, k = 0.75, the same band the website publishes:
  `p10 = p50 - k (p50 - p10_raw)`, `p90 = p50 + k (p90_raw - p50)`. k was fitted
  on the 2024-H2, 2025-H1 and 2025-H2 backtests and held 83.7% of Jan–Jun 2026
  actuals ([sarima-calibration-2026.md](sarima-calibration-2026.md)) and 85.2% of
  Jul–Nov 2026 (scored after the data arrived, k not refit; `docs/score_2026_h2.json`). It is set in
  `configs/model.yaml` (`interval_scale.SARIMA`); `tests/test_api.py` checks it
  against `docs/sarima_calibration_2026.json`.
- `p10_raw`/`p90_raw` are SARIMA's own band, which covered 96.7% of the Jul–Dec
  2025 test actuals (over-wide). The leaderboard scores and labels that band
  ("raw: no method passed validation", from `calibration.models.SARIMA`).
- `interval` says which band P10/P90 is: `calibrated: true`,
  `method: "width_factor"`, and a `label` equal to the website's
  `interval_method` for SARIMA. At `as_of` 2025-06-30 the P50, P10 and P90
  equal `website/data/forecasts_sarima.json` to within two riders (the site
  rounds to whole riders, and fits differ slightly between machines; the
  largest difference measured is 1.03). This tolerance is part of the contract:
  the API runs Python 3.11 with pandas 2.2 and statsmodels 0.14.4, while the
  benchmark that wrote the site's forecasts runs Python 3.14 with pandas 3 and
  statsmodels 0.15, so the served P50 can differ from the site's by up to 2
  riders. `tests/test_api.py` (`test_backtest_equals_the_websites_sarima_forecasts`)
  enforces that bound.
- A NaN or infinite bound comes back as `null`, with a line in `warnings`.

## Response

```json
{
  "station_id": "EM",
  "horizon_hours": 6,
  "generated_at": "2026-12-09T21:50:37.120927Z",
  "model": "SARIMA(0, 1, 1)x(0, 1, 1, 12)",
  "interval": {
    "calibrated": true,
    "method": "width_factor",
    "nominal_level": 0.8,
    "label": "width factor k = 0.75 on the model's own band, fitted on 2024-H2 to 2025-H2, validated on Jan-Jun 2026: 83.7%",
    "description": "SARIMA's own P10/P90 band (nominal 80%) with each half-width around P50 multiplied by the width factor k = 0.75, as on the website; p10_raw/p90_raw are the model's own band."
  },
  "forecasts": [
    { "timestamp": "2025-07-01 00:00:00", "p10": 412748.6, "p50": 435764.3, "p90": 458780.1,
      "p10_raw": 405076.7, "p90_raw": 466452.0 }
  ],
  "warnings": []
}
```

The response to `{"station_id": "EM", "horizon_hours": 6, "as_of": "2025-06-30"}`
from the code (run locally on 2026-12-09); first of six rows shown, values
rounded here. The website's EM row for 2025-07 is P10 412,749, P50 435,764,
P90 458,780. `p10_raw`/`p90_raw` are new in this version; older responses lack
them.

## Errors

- Unknown station → `404`.
- Malformed `as_of`, or one that leaves fewer than 24 months of history → `400`.
- If `configs/model.yaml` names a conformal calibration method for SARIMA but no
  matching fitted calibrator ships with the API → `503`, so a raw band is never
  served under a calibrated label. (With such a method the calibrator's band is
  served and the width factor is not applied.)

## Where the data comes from

With `SERVING_STORE_DIR` set (as on Cloud Run), the API serves the latest store
the cloud ingest job published, verified by sha256, and falls back to the store
baked into its image on any failure. See [deployment.md](deployment.md#how-the-api-picks-its-store).

## Run and test locally

The feature store is committed, so no pipeline run is needed. The API runs on
Python 3.11, the version its image uses; its numpy, pandas, pyarrow, scipy and
statsmodels pins have no Python 3.14 wheels, so it gets its own venv:

```bash
python3.11 -m venv ~/.venvs/tdf-api-py311
source ~/.venvs/tdf-api-py311/bin/activate
pip install fastapi==0.115.0 "uvicorn[standard]==0.30.0" pydantic==2.7.0 pandas==2.2.0 pyarrow==16.0.0 numpy==1.26.4 PyYAML==6.0.1 scipy==1.14.1 patsy==1.0.1 statsmodels==0.14.4 httpx==0.28.1 pytest==9.2.0
python -m pytest tests/test_api.py tests/test_api_serving_store.py tests/test_ingest_gate.py -q
python -m pytest tests/test_cloud_ingest.py -k api_accepts -q
uvicorn machine_learning_files.api:app --reload --port 8080
```
