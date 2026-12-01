### Task 3: Network, paths and rider assignment

**Files:** Create `crowding/network.py`, `scripts/build_bart_network.py`, `tests/fixtures/crowding/toy_network.json`, `tests/fixtures/crowding/gtfs_small/`. Test `tests/test_crowding_network.py`. Task 11 creates `data/crowding/network.json` and `data/crowding/MANIFEST.md`.

**Interfaces:**
- `network.json` has:
  - `version: 1`, `feed_sha256`, `source_url`, `published_on`, `valid_from`, `valid_to`
  - `patterns: [{id, day_types, stations, offsets_min}]`, one per direction. Offsets are departures, except for the last station, which is an arrival.
  - `operating: {day_type: {"EM>MT": [5, ..., 25]}}`
- `load_network(path: Path) -> Network`, with `.sha256`, `.sections(day_type) -> tuple[str, ...]`, `.operating(day_type) -> set[tuple[str, int]]`, `.path(origin, destination, day_type) -> Path`, and `.direct(origin, destination, day_type) -> tuple[tuple[str, float], ...] | None`.
- `Path` has `.sections: tuple[tuple[str, float], ...]` (each section and the minutes until it starts) and `.total_min: float`.
- `assign(trips: pd.DataFrame, network: Network, cfg: dict) -> AssignResult`
  - `trips` has the Task 2 columns.
  - `.sections` has `service_date, section, service_hour, riders`.
  - `.same_station`, `.clamped` and `.unassigned` are rider counts. Each section is written `"FROM>TO"`.

**Rules:**
- **Path:** the shortest scheduled travel time plus `transfer_minutes` for each transfer. Break ties by fewest transfers, then by the list of station codes. Only patterns that run on that day type count.
- **Timing:** riders are spread evenly across their hour. A section starts `m` minutes into a trip of `T` minutes. For entry hours, use `x = m`: give `1 - frac(x/60)` of the riders to hour `h + floor(x/60)`, and the rest to the next hour. For exit hours, use `x = T - m`: give `1 - frac(x/60)` to hour `h - floor(x/60)`, and the rest to the hour before it.
- **Edges:** keep hours outside 3..26 in the nearest valid hour and count them in `clamped`. Same-station trips use no section and are counted. A valid pair with no path raises `NoPath`; nothing is silently dropped.
- **Direct legs:** return a result only if every direct pattern for that day type uses the same sections; otherwise return `None`. Use the median offset.

- [ ] **Step 1: Write the failing tests.** The toy network has an `A-B-C` pattern with offsets 0, 10 and 30.

```python
def test_entry_hour_moves_riders_forward():
    got = by_section_hour(assign(one_trip("A", "C", hour=8, riders=60), TOY, cfg("entry")))
    assert got == {("A>B", 8): 60, ("B>C", 8): 50, ("B>C", 9): 10}

def test_exit_hour_moves_riders_back():
    got = by_section_hour(assign(one_trip("A", "C", hour=8, riders=60), TOY, cfg("exit")))
    assert got == {("A>B", 7): 30, ("A>B", 8): 30, ("B>C", 7): 20, ("B>C", 8): 40}

def test_every_section_on_the_path_gets_every_rider():
    r = assign(many_trips(), TOY, cfg("exit"))
    assert r.unassigned == 0
    assert r.sections.riders.sum() == pytest.approx(expected_rider_sections())

def test_patterns_that_disagree_give_no_direct_leg():
    assert SPLIT.direct("A", "D", "weekday") is None
```

  Compare the rider dictionaries with `pytest.approx`. Also test a transfer that adds 5 minutes, tie-breaking, riders moved past hour 26, same-station trips, a weekday-only pattern, and a GTFS fixture that produces the expected network JSON twice, byte for byte.
- [ ] **Step 2:** Run `pytest -q tests/test_crowding_network.py`. Expected: FAIL.
- [ ] **Step 3:** Implement. `scripts/build_bart_network.py --gtfs ZIP --source-url URL --published-on DATE --out PATH` uses only the standard library. For each route, direction and day type, it keeps stop patterns that make up at least 5% of trips and uses median run times. `operating` includes every hour with a scheduled departure. The station map must cover all 50 codes exactly, or the script exits 1.
- [ ] **Step 4:** Run it. Expected: PASS.
- [ ] **Step 5:** Commit `feat(crowding): network and rider assignment`.

