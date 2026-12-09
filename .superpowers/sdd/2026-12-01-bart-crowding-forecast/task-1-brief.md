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

