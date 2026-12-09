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

