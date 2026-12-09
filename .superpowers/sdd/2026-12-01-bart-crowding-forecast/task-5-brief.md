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

