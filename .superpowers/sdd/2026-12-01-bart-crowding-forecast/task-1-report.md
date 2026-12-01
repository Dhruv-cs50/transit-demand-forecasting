# Task 1 report
Built crowding/contract.py, crowding/__init__.py, configs/crowding.yaml, tests/test_crowding_contract.py (plus is_other_holiday).
Holiday rules in YAML: `fixed` (month/day) and `nth_weekday` (weekday 0=Mon, nth, -1 = last).
RED: `pytest -q tests/test_crowding_contract.py` -> ModuleNotFoundError: No module named 'crowding.contract' (collection error; expected, module absent. An empty crowding/ dir existed as namespace pkg so message named crowding.contract).
GREEN: 14 passed. Full suite: 609 passed, 2 skipped, 38 warnings (595+14 new; warnings unchanged).
Self-review: tests cover clock changes (autumn repeated hour, spring missing hour), Christmas/Veterans Day, 2026 holiday dates, invalid hour/date_meaning, wape errors.
Concern: other_holiday uses observed dates, so e.g. a Friday observed July 3 (when July 4 is Saturday) is other_holiday while July 4 itself is sunday_holiday.
