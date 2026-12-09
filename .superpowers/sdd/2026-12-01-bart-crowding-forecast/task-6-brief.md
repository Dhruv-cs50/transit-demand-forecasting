### Task 6: Evaluation stages and ship rule

**Files:** Create `crowding/evaluate.py`. Test `tests/test_crowding_evaluate.py`.

**Interfaces:**
- Consumes: Tasks 1-5.
- Produces:
  - `ship_decision(comparison: pd.DataFrame, test: pd.DataFrame) -> Decision`. Each frame has `month, abs_err_model, abs_err_baseline, actual`. `Decision` has `.method: Literal["stations", "baseline"]` and `.rules: dict[str, bool]`.
  - `python -m crowding.evaluate {selection,comparison,test} --data ROOT --network PATH --out evaluation/outputs/crowding --workers N`
  - `python -m crowding.evaluate replay --target 2026-12 --cutoff 2026-10-31 --data ROOT --network PATH --method configs/crowding_method.json --out PATH`
  - The `test` stage also writes `configs/crowding_method.json`: `method`, the station spec, share and baseline settings, `network_sha256`, `code_commit` and the sha256 of each stage report.

**Rules:**
- Every stage calls `require_confirmed` first. Each writes one new report file and **refuses to run if that file exists**. There is no `--force`.
- **`selection`:** choose the station model by pooled station-day WAPE. With that model fixed, choose shares by pooled section WAPE. Choose the baseline's `n` by its own pooled section WAPE, and use the same `n` for its station-day scores. Break ties by config order. A candidate is out if any fit fails; if none are left, stop.
- **`comparison`:** needs a committed selection report. It uses those choices and the same network, and never searches.
- **`test`:** also needs a committed comparison report. Run it once and report it even if the comparison rules already failed.
- **Days:** score all 365 comparison days, and all test days except 2026-10-31, which is still open (see Global Constraints). Refuse to score any other open day.
- **Score** every operating section-hour, with missing values as 0. Report riders that fall outside operating hours as a separate share, for both the forecast and the reconstructed actual. Pool by adding absolute errors and actuals, never by averaging months.
- **Also report:** station-day WAPE; origin, destination and hour WAPE by month and day type; bias; section WAPE by month, day type and holiday; warnings; and how often the model's and baseline's labels match the reconstructed label. Label matching starts in Task 7, so report it as `null` until then. Task 7 fills it in before any real run.
- `replay` output always has `"kind": "backtest"`. It refuses to run if the method's network hash differs, or if the cutoff is not `cutoff_for(target)`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_exactly_five_percent_and_eight_wins_ships_stations():
    d = ship_decision(months(model=19, base=20, wins=8), months(model=20, base=20, n=3))
    assert d.method == "stations"

@pytest.mark.parametrize("comparison,test", [
    (months(model=19.01, base=20, wins=12), months(model=19, base=20, n=3)),
    (months(model=19, base=20, wins=7), months(model=19, base=20, n=3)),
    (months(model=19, base=20, wins=8), months(model=20.01, base=20, n=3)),
])
def test_any_failed_rule_ships_the_baseline(comparison, test):
    assert ship_decision(comparison, test).method == "baseline"

def test_stage_refuses_to_overwrite_its_report(tmp_path):
    (tmp_path / "test.json").write_text("{}")
    with pytest.raises(FileExistsError):
        run_stage("test", out=tmp_path, **ARGS)
```

  `months(...)` builds pooled totals with the exact WAPEs and number of wins given. Ties must not count as wins. Also test that the stages must run in order, uncommitted earlier reports are refused, every stage uses the right target months and cutoffs, two runs give the same report apart from `generated_at`, an unconfirmed source is refused, and the replay is labelled.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_evaluate.py`. Expected: FAIL.
- [ ] **Step 3:** Implement. Compare pooled totals and allow only 1e-12 for floating-point rounding.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): fixed evaluation stages and ship rule`.

