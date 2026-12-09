# Task 6 decisions (controller, 2026-12-08). Requirements alongside task-6-brief.md.

Task 6 is split into two stories, done in order:
- **6a: scoring and rules** (`crowding/evaluate.py` core + `tests/test_crowding_evaluate.py` + one block in `configs/crowding.yaml`)
- **6b: stages and CLI** (`run_stage`, `replay`, `python -m crowding.evaluate`, the memory measurement), which adds to the same files

## Shared decisions

D1. **Ship rule settings.** Add this block to `configs/crowding.yaml`, with exactly these values; a test asserts them:
```yaml
ship_rule: {min_improvement: 0.05, min_wins: 8, comparison_months: 12, test_months: 3}
```
`ship_decision(comparison, test, rule: dict | None = None)` reads `load_config()["ship_rule"]` when `rule` is None.
- It raises `ValueError` unless the comparison has exactly `comparison_months` distinct months and the test has `test_months`, each month appearing once. It also raises if any value is negative or non-finite, or if either frame's total actual is 0.
- `Decision` is a frozen dataclass: `.method`, `.rules = {"improvement": bool, "wins": bool, "test": bool}`, plus `.comparison_wape_model`, `.comparison_wape_baseline`, `.wins`, `.test_wape_model` and `.test_wape_baseline` (floats and an int).

D2. **Rule arithmetic.** Use pooled totals: WAPE = 100 × sum(abs_err) / sum(actual) over the frame's months.
- Rule 1: `wape_model <= (1 - min_improvement) * wape_baseline + tol`.
- Rule 2: count months where `abs_err_model < abs_err_baseline - tol_m`; a tie is not a win. The rule needs at least `min_wins` months.
- Rule 3: the test frame's `wape_model <= wape_baseline + tol`.
- `tol = 1e-12 * max(1, abs(rhs))`, and `tol_m` is the same with that month's `abs_err_baseline`. Make the floating-point allowance relative in this way, never larger. In the brief's examples, 19 vs 20 passes and 19.01 vs 20 fails.
- `method` is "stations" only if all three rules hold. Rule 3 is still computed and reported when rules 1 or 2 have already failed.

D3. **Scoring sections (6a).**
- `section_errors(forecast, actual, network, cfg) -> pd.DataFrame`
  - Inputs: the forecast and the reconstructed actual, both with `AssignResult.sections` columns (`service_date, section, service_hour, riders`).
  - Output: one row per (service_date, section, service_hour) in the **operating cells** for that date's day type, with columns `service_date, day_type, holiday, section, service_hour, forecast, actual, abs_err`. Missing values count as 0.
  - `holiday` is True on Sunday-service and other holidays.
  - Riders outside operating cells aren't scored. Report them through `outside_share(frame, network, cfg) -> float`: outside riders as a share of all riders, for each input separately.
  - Day types come from `contract.day_type`, worked out once per date.
- `station_errors(forecast_rows, actual_rows) -> pd.DataFrame`: `service_date, station, forecast, actual, abs_err`. Both inputs must cover exactly the same (date, station) set, or raise `ValueError`.
- `od_errors(forecast_trips, actual_trips, cfg)`: totals by (month, day_type, origin, destination, service_hour), joined with missing as 0. Returns WAPE by month and day type.
- `wape(frame) -> float` (pooled), `bias(frame) -> float` = 100 × sum(forecast − actual) / sum(actual), and `month_totals(frame) -> DataFrame` (`month, abs_err, actual`).
- `ship_decision`'s frames come from joining the model's and baseline's `month_totals`. The actuals must match exactly, or raise `ValueError`.

D4. **Report guards (6a).**
- `write_report(path, payload) -> str` writes canonical JSON (sorted keys, 2-space indent, final newline). It opens with exclusive create (`"x"`), so if the file already exists it raises `FileExistsError` and changes nothing. It returns the sha256 of the bytes it wrote.
- `require_committed(path)` raises `RuntimeError` unless the file is tracked by git in the repository that contains it, and its content equals HEAD's version. Use `git -C <repo> ls-files --error-unmatch` and `git diff --quiet HEAD -- <file>`, with no shell.
- `code_identity(repo) -> {"commit": sha, "dirty": bool}`. `dirty` means tracked files under `crowding/` or `configs/crowding.yaml` differ from HEAD.

D5. **Periods and cutoffs (6a).**
- `stage_months(stage, cfg) -> list[str]`: selection, comparison or test, from `periods`. The gap month is never scored.
- Each month M uses forecast cutoff `cutoff_for(M)`.
- **Actuals** come from one `History.until(root, ACTUALS_CUTOFF)`, where `ACTUALS_CUTOFF` is the last day of the test period (2026-10-31). Every stage uses it. This keeps at most two `History` objects in memory (one for forecasts, one for actuals), and the test never reads November.
- `scored_days(month, actual_history) -> list[date]`: every day in the month up to `actual_history.last_full_day`. The only day that may be missing is 2026-10-31, the last day of the test period. Any other missing day raises `ValueError`.

## 6b only

D6. `run_stage(stage, *, data, network, out, workers, cfg=None, repo=None, allow_dirty=False, method_out=Path("configs/crowding_method.json")) -> dict`.
- The CLI uses only the plan's flags, plus `--config` (default `configs/crowding.yaml`). There's no `--force`, and `allow_dirty` is Python-only, for tests.
- Order of checks: `require_confirmed`; the earlier report is committed (comparison needs `selection.json`, test needs `comparison.json`); then the report file must not exist yet. Then `history.first_day >= history_start`, or raise. Refuse to run if the code is dirty, unless `allow_dirty`.

D7. **Selection**, two passes over the 12 months, with one forecast `History` open at a time:
- **Pass A:** run every station candidate in config order, and score station days. Keep each candidate's rows for each month in memory (they're small).
  - `FitFailed` removes that candidate.
  - `BrokenProcessPool`, `ImportError` or any other error fails the whole run: no report is written, and the original error is raised.
  - Choose the lowest pooled station-day WAPE, with ties going to the earlier candidate.
- **Pass B:** with the chosen station rows, score each share candidate (`share_weeks` × `share_alpha`, weeks as the outer loop) by pooled section WAPE. `NoShares` removes that candidate. Then score each baseline `n` by its own pooled section WAPE.
- If no candidate is left at any step, raise `RuntimeError` and write no report.

D8. **Comparison and test** use exactly the selected settings, with no search.
- **Comparison report:** monthly totals for both methods, and rules 1 and 2.
- **Test report:** rule 3 and the final `Decision`. Write `method_out` with exclusive create:
  - `method`, `station_spec`, `share_weeks`, `share_alpha`, `baseline_days`, `network_sha256`, `code_commit`;
  - the sha256 of each stage report: `{"selection": ..., "comparison": ..., "test": ...}`, with the test report's hash taken from `write_report`'s return value.

  The test stage still runs, and writes this file, when rules 1 or 2 failed.

D9. **Each report has:**
- `stage`, `kind` ("evaluation"), `generated_at`;
- the months with their cutoffs, `actuals_cutoff`, scored days per month and any days left out;
- `inputs`: the sha256 of each `trips/*.parquet` and `meta.json` read, the network sha256, the config file's sha256, and `code_commit` and `dirty`;
- the candidates' settings and scores;
- the chosen settings, or the decision;
- WAPE and bias: station-day pooled and by month; section pooled, by month, by day type and holiday vs not; OD-hour by month and day type (station method only);
- outside-operating shares for the forecast and actual;
- `label_match: null` (Task 7);
- warnings: from station fits, and from `NoShares` or `FitFailed` removals;
- `largest_forecast`: for each candidate, the largest station-day forecast divided by that station's largest past station-day riders (station, date and ratio).

Apart from `generated_at`, two runs on the same inputs must give byte-identical reports.

D10. `replay(target, cutoff, *, data, network, method, out, cfg=None)`
- Raise `ValueError` unless `cutoff == cutoff_for(target)`. Raise `ValueError` if `load_network(network).sha256 != method["network_sha256"]`.
- Use the method's settings: the chosen station model, or the baseline if `method == "baseline"`. Never search.
- Write the following with exclusive create; refuse if any exists:
  - `<out>/replay-<target>.json`, with `kind: "backtest"`, the same identity fields as D9, and the forecast summary;
  - `<out>/replay-<target>-stations.parquet` and `<out>/replay-<target>-sections.parquet` (the baseline's too, if it's the method).
- Score the replay only if its target month is complete in the data, and record the days covered. Otherwise set `"scores": null, "status": "waiting for data"`.

D11. **Workers and memory (6b measurement).** On made-up data, measure the main process **and all its workers, including CmdStan processes**, for a stage run on 3 months with 1 and with 4 workers. Follow the Measuring rules in `memory-design.md`. Recommend 4 or 8 workers from the measured peaks.
- Pressure level 2 means at most 1 GB in total.
- Never run `baseline_sections` at 58 months at level 2.
