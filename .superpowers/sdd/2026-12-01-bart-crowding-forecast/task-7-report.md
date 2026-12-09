# S12-07 (Task 7: labels and serving table) — implementer report

**Status:** DONE
**Commit:** 4b55f8d `feat(crowding): labels and serving table` (no attribution trailer; files: crowding/table.py, crowding/evaluate.py, tests/test_crowding_table.py, tests/test_crowding_evaluate.py)

## Tests
- Test-first: test_crowding_table.py failed at collection (no `crowding.table`); the evaluate tests failed at import (no `label_counts`). Both passed after the code was written.
- `-W error -p no:cacheprovider`, both files: 175 passed (42 table + 133 evaluate, 3 of them new).
- py314 suite (free memory 38% at start): 1393 passed, 2 skipped, 38 warnings, 80 subtests passed (440 s).
- Table size, worst case (all 50 stations on one line in both directions, 98 sections, every section running all 24 hours on all 3 day types, 31 days, 5-digit riders, the "moderate" label, direct times that need 6 decimals): **3,279,081 bytes** (under 5 MB).

## What was built
- `crowding/table.py`: `thresholds`, `level`, `level_codes` (the vectorised form, tested to match `level` at both edges), `build_table`, `table_bytes`, `forecast_id`, and the constants `WEEKS=12`, `STALE_DAYS=62` and `LEVELS`.
- `thresholds` reads and reconstructs one complete week at a time with `History.trips` and `sections.reconstruct`. It never opens a History.
  - It projects each day onto that day type's operating grid, with missing cells as 0, and drops riders outside operating cells.
  - Disruption days are taken out before reconstructing.
  - It applies `numpy.percentile(values, [33, 67])` (linear) for each directional section.
- evaluate.py: `label_counts(errors, cuts)` works on the `section_errors` grid, so label match covers exactly the cells that WAPE scores. It is wired in through `_section_month(..., cuts)`.
  - Thresholds are computed once per month from that month's already-open forecast History: in selection pass B only, and in each comparison and test month.
  - In replay, they are computed from the cutoff History before `del history`.
  - Stage reports get `label_match = {"stations"|"baseline": {matched, cells, share, by_month: [...]}}`.
  - Replay gets the same block for its target month, or `null` while it is waiting for data.

## Design choices the brief left open
1. **`meta` is exactly** `forecast_type` (month_ahead|refreshed), `method` (stations|baseline), `data_through`, `created_at` (`YYYY-MM-DDTHH:MM:SSZ`) and `day_types` ({ISO date: day type}).
   - `build_table` takes no cfg, so the caller supplies the target days and their day types (from `contract.day_type`).
   - Any extra or missing key is refused.
2. **Every operating cell of every target day is in `days`.** A cell the forecast has no row for gets 0 riders and its level (Task 9 treats a missing cell as "unavailable"). Non-operating cells are dropped. A forecast row on a date that isn't a target day, or on a section the network doesn't run on those day types, raises ValueError.
3. **Freshness:** every target day must satisfy `0 < day - data_through <= 62` (`STALE_DAYS`, which a test checks against `stale_days` in the config). `data_through` is the cutoff, per the plan's Global Constraints.
4. **Rounding:** riders are rounded half-up (`floor(x + 0.5)`) after the level is set, and stored as JSON ints. Direct start minutes are rounded to 6 decimals, the network file's own precision. Times are whole or half seconds, so this moves none of them by as much as 1 ms.
5. **Serialisation:** `table_bytes` writes compact canonical JSON (sorted keys, `separators=(",", ":")`, no NaN, a final newline). This is not write_report's indent=2, which would put the worst case over 5 MB.
6. **forecast_id (R6):** `<created_at as YYYYMMDDTHHMMSSZ>-<first 8 hex of sha256(table_bytes(table without the "forecast_id" key))>`. Every other key is covered. Tasks 8a and 8b can recompute it with `table.forecast_id(table)`.
7. **Lists in the table:**
   - `sections` holds every section that runs on the table's day types, sorted.
   - `stations` holds the codes on those sections, with names from `bart_stations.CODE_TO_NAME`. A non-BART code raises.
   - `direct` lists the table's day types only, for every ordered pair whose `Network.direct` is not None.
8. **Thresholds fail closed:**
   - ValueError if the weeks start before `history_start`.
   - ValueError if every day is left out.
   - ValueError if a section that operates on some day type has no hours left (the message names the section).
   - ValueError for a bad disruption entry. A date is accepted as either a YAML date or ISO text.
   - `build_table` and `label_counts` raise if a needed section has no thresholds, or if its thresholds are not finite or have p33 > p67.

Re-checked at HEAD 4b55f8d: both files pass with `-W error` (175 passed). The commit lists exactly the 4 paths and has no trailer.

## Concerns and notes for Tasks 8a and 8b
- None blocking.
- **Cost of thresholds.**
  - Each stage adds one 12-week reconstruction per scored month, and each replay adds one; on real data this is about 84 days through `assign`, a week at a time.
  - A replay that is waiting for data still pays for this, because it computes thresholds before it checks for the target's file.
  - None of this has been measured on real data: that belongs to Task 11.
- **`build_table` trusts `meta["day_types"]`.** It has no cfg, so it can't check holidays. A wrong day type (for example Thanksgiving as "weekday") would silently give the wrong cells and labels. The caller must build it with `contract.day_type(d, cfg)`. Put this in the Task 8 brief.
