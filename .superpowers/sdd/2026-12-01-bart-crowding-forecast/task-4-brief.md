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

