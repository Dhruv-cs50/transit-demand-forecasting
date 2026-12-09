# Task 2 report: source checks and the leak-proof history

**Status:** DONE_WITH_CONCERNS. Nothing blocks the next task. Concerns 1 and 6 are fixed; see
the fix report at the end. The test results before it describe the first commit only. Tasks 3
and 5 must still act on concern 4. Task 8 must still combine the years (concern 1) and
act on concern 2.

**Commit:** `0a7ae42 feat(crowding): check hourly files and block leakage`, then
`6d51d04 fix(crowding): reject open days inside history; keep raw values out of errors`, then
`7ed4ce2 fix(crowding): reject a non-UTF-8 header as a columns error` (review fix round 1, at the end)

## What I built

- `crowding/source.py`: `normalise`, `combine`, `write_months`, `station_days`, `MonthInfo`,
  `History`, `SourceError`, `LeakError`.
- **Parser:** pyarrow's streaming CSV reader, in chunks of `BLOCK_BYTES` (16 MB). It rejects
  short and long rows but accepts blank fields, so `columns` and `unreadable` stay separate.
  Each chunk is dictionary-encoded, and each distinct value is parsed once.
- **Order of checks:** within a chunk, `columns`, `unreadable`, `station`, `negative`. After
  the whole file is read, `future_date`, `missing_date`, `duplicate`. An error in an earlier
  chunk is reported before one in a later chunk. Future dates come before gaps because a
  stray future date also creates a gap. Since the fix, errors contain no raw field
  values.
- **Duplicates:** one check over the whole file, and again in `combine`, so chunk boundaries
  don't matter. It uses one int64 key per row.
- **Frame types:** dates are `datetime64[us]`; `riders` and `service_hour` are int64 (a small
  int type could overflow in later hour arithmetic). Stations are a fixed category type with
  sorted codes, so category order is text order.
- **Hashes:** SHA-256 of UTF-8 CSV with no header, columns in `TRIP_COLUMNS` order, sorted by
  service date, hour, origin and destination. One test rebuilds them with the standard
  library only.
- **attrs:** pandas saves `df.attrs` in parquet, so they are cleared before writing and
  after reading. `combine` doesn't carry the per-file drop counts over.
- **`write_months`:** checks `meta.json` first and writes it before any month. Each file goes
  to a temporary name in the same folder, then `os.replace`. Months are never deleted.
- **`History`:** only files up to the cutoff's month are opened. Rows after the cutoff and
  open-day rows are filtered out during the parquet read. The object is frozen, holds only
  the filtered frame and keeps no path.
- `configs/crowding.yaml`: `has_header: false`, marked unconfirmed. This broke the exact-match
  assertion in `tests/test_crowding_contract.py`, so I added the key there.

### The `columns` / `unreadable` rule (my reading of the decision)

| Field | `columns` | `unreadable` |
| --- | --- | --- |
| date | a number of up to 4 digits, or four letters/digits with a letter | blank; any other bad date, including `20261101` and `11/01/2026` |
| hour, riders | any text that isn't a number, including `abc` | blank; hour outside 0..23; a fraction, including `1.0`; a number over 15 digits; a `+` sign |
| origin, destination | not four letters/digits with a letter, such as `EM`, `1234`, `Embarcadero` | blank |

Blank includes whitespace, `NaN`, `NULL`, `None` and `N/A`. Values are not stripped, so `" 8"`
is rejected as `columns`. Empty files, or files with only a header, are `unreadable`. A
missing file still raises `FileNotFoundError`. `History.until` raises `SourceError("meta ...")`
if `meta.json` is missing or invalid, and `write_months` uses the same name for a conflict.
For service-dated files, a month is complete when all its *service* dates are present.

## TDD evidence

I wrote the fixture and all the tests before `crowding/source.py`.

**RED:** `~/.venvs/tdf-py314/bin/python -m pytest -q tests/test_crowding_source.py -p no:cacheprovider`

```
tests/test_crowding_source.py:15: in <module>
    from crowding import source
E   ImportError: cannot import name 'source' from 'crowding' (/Users/dhruvshah/transit-demand-forecasting/.claude/worktrees/relaxed-knuth-1dbdbf/crowding/__init__.py)
=========================== short test summary info ============================
ERROR tests/test_crowding_source.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 1.03s
```

Expected, because the module didn't exist. Python reports `cannot import name` rather than
`module not found` because the `crowding` package already exists. This RED covers the whole
file at once; I did not watch each test fail separately. The deliberate breaks below check
that the tests can fail.

**First run after implementing** (both crowding test files, `-W error`): every source test
passed. The one failure was the contract test, as expected from the new key:

```
E         Left contains 1 more item:
E         {'has_header': False}
FAILED tests/test_crowding_contract.py::test_config_contract_is_unconfirmed_with_candidates
1 failed, 116 passed in 3.04s
```

**GREEN:** `~/.venvs/tdf-py314/bin/python -m pytest -q tests/test_crowding_source.py tests/test_crowding_contract.py -p no:cacheprovider -W error`

```
........................................................................ [ 61%]
.............................................                            [100%]
117 passed in 1.52s
```

(103 source tests and 14 contract tests.)

**Full suite, before committing:** `~/.venvs/tdf-py314/bin/python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider`

```
712 passed, 2 skipped, 38 warnings, 80 subtests passed in 72.02s (0:01:12)
```

The baseline was 609 passed, 2 skipped and 38 warnings, so this is 103 more tests and no new
warnings.

## Deliberate breaks

In a scratch copy, since deleted, I made 20 one-line changes to `source.py` and ran the source
tests after each. All 20 made the tests fail. They covered:
- **History:** showing the open day; removing the service-date filter; removing all filters;
  reading every month; removing `LeakError`, or making it one day late; skipping the
  missing-month check; ignoring the first stored day in `complete_weeks`
- **Writing:** non-atomic writes; keeping attrs; ignoring a meta conflict; always hashing all
  days; not sorting; ignoring the date meaning for `last_day_complete`
- **Reading:** no duplicate check in `normalise` or in `combine`; leaving the destination out
  of the key (this one failed in the shared fixture's setup, with a false `duplicate`); not
  catching `EOFError`; the 3 AM boundary off by one; `history_start` off by one

I did not separately test removing only the `calendar_date` filter. With correctly mapped
rows it can't change the result, because `service_date <= cutoff - 1 day` already implies
`calendar_date <= cutoff`. It's there as a second safeguard.

## Scale check

One run on this Mac with one made-up `.csv.gz` year of 9,853,978 rows (not committed, since
deleted). The real row count is unknown. Peak memory was about 0.9 GB, reached in `normalise`;
it did not rise after that. I did not measure five years together.

| Step | Time |
| --- | --- |
| `normalise` | 2.8 s (335 MB frame) |
| `combine` (one frame) | 0.8 s |
| `write_months` (12 months) | 11.1 s |
| `History.until` (cutoff 2025-10-31, 10 months) | 0.4 s |
| `station_days` / `trips` | 0.4 s / 0.03 s |

## Files changed

- New: `crowding/source.py`, `tests/test_crowding_source.py`,
  `tests/fixtures/crowding/hourly_unconfirmed.csv`, `tests/fixtures/crowding/README.md`
- Edited: `configs/crowding.yaml` (one line), `tests/test_crowding_contract.py` (one key)

`git check-ignore` matched neither fixture file.

## Self-review

- **Leaks:** `trips`, `station_days` and `complete_weeks` use only the filtered frame and the
  dates saved with it. Tests cover six cutoffs (month ends, mid-month, the first of a month),
  later files present, replaced by junk or misfiled under an earlier month, changes to a
  returned frame, and service-dated data. The guarantee is for `History.until`. Python can't
  stop code from building `History(...)` directly or reading the parquet files itself.
- **`service_slot` match:** tested through `normalise` for hours 0..23 and both meanings,
  including both clock changes, month and year ends, and a leap day. Skipped or repeated
  wall-clock hours are treated as ordinary hours, as `service_slot` does.
- **Scope:** nothing under `models/`, `evaluation/`, `machine_learning_files/`, `website/`,
  `data/` or `docs/` changed. `.playwright-mcp/` is untouched.

## Concerns

1. **FIXED in `6d51d04`:** an open day inside the history now raises `open_day`. Task 8 must
   still combine the years before writing, or later cutoffs will be rejected.
2. **`write_months` never removes a month.** If a replacement file no longer has a complete
   month, that month's old parquet stays and `History` still accepts it. Task 8 should use a
   fresh root for each run. Replacement is also atomic per file, not across months, so a
   failed run can leave a mix of old and new months.
3. **A shortened plain `.csv` can pass.** Gzip detects truncation, but a `.csv` cut at a row
   boundary, or partway through the last rider count, can look valid. Uploading `.csv.gz`, or
   checking a known size or hash, avoids this.
4. **Station columns are categories.** `trips.origin + ">" + trips.destination` raises an
   error unless the columns are first converted with `.astype(str)`. Tasks 3 and 5 need to
   know. `station_days().station` is plain text.
5. **The `columns` / `unreadable` table is partly my interpretation**, especially `abc` in a
   number column. Either way the file is rejected; only the error name changes.
6. **FIXED in `6d51d04`:** raw values are no longer in any `SourceError` message, `__cause__`
   or `__context__`.

# Fix report: `6d51d04`

Files changed: `crowding/source.py` and `tests/test_crowding_source.py`.

## 1. Open days inside the history

- `meta.json` now looks like
  `{"date_meaning": "calendar", "last_day_complete": {"2026-11": false}}`. Writing a month
  updates only that month's flag. Each update replaces `meta.json` atomically.
- For calendar-dated roots, `History.until` raises `SourceError("open_day <months>...")` if any
  month from the first stored month up to, but not including, the cutoff's month has a flag
  that isn't exactly `true`. A missing flag, `false`, `"true"` and `1` are all rejected. The
  cutoff's own month may be open. Service-dated roots store flags but don't check them. If
  `last_day_complete` isn't a JSON object, the error is `meta`.
- **Write order:** a flag becomes `false` **before** its month file is replaced, and `true`
  **after**. So a `true` flag always means the month file on disk is complete. A failure can
  make a complete month look open, and writing the month again fixes that.
- **Failure tests:** for all six pairs of old state (no file, open or complete) and new state
  (open or complete), the run is stopped before each `os.replace` in turn. Two more tests
  cover the point just after the parquet file is replaced: open to complete, where saving
  the flag fails, and complete to open, where the run stops at once. In the first, I rewrite
  November as open, then as complete. All end in `open_day`. These tests simulate a failed
  process. There is no `fsync`, so they say nothing about power loss.
- Two yearly files written separately, in either order, now give `open_day ... 2025-12` at
  2026-01-01 and 2026-02-28. With `combine`, the 2026-02-28 cutoff works and includes
  December 31's 12-3 AM hours.
- **Changed test:** `test_failed_write_keeps_the_old_month...` no longer compares
  `meta.json`, because the flag is now meant to change first. It still compares every other
  file and so still catches leftover temporary files. The `meta.json` check in
  `test_second_date_meaning...` now reads only `date_meaning`; its before-and-after comparison
  still covers the whole file.

## 2. No raw values in errors

- The reader keeps only the library error's type name, and raises `SourceError` after the
  `except` block ends. Nothing is attached as `__cause__` or `__context__`. (This missed two decoding
  errors, fixed in `7ed4ce2`; see review fix round 1.) This also covers
  `BadGzipFile`, whose message quotes the file's first two bytes, and errors from reading
  `meta.json`.
- **Bad values:** the message gives the check, the column, how many distinct bad values that
  chunk has, and the first bad data row. Data rows are counted from 1 across chunks, without
  the header or empty lines. If several columns fail the same check, only the first is named.
- **Headers:** the message lists the missing expected columns. If none are missing, it gives
  the field counts or says the order is wrong. It never quotes the file.
- **Stations:** `combine` and `write_months` give only the number of unknown codes.
- Parsed dates can still appear in `missing_date` and `future_date` messages, as you allowed.
  The file name also appears.
- **Tests:** 18 row and header cases, 4 unreadable files (cut, damaged and fake gzip, and bad
  UTF-8), and `combine`/`write_months` errors. They check `str`, `repr`, `args`, notes and
  `format_exception_only` for every linked exception, plus the full formatted traceback. The
  odd values are stored in constants, so test source lines in a traceback don't contain them.
  One exception is `-77`, the bad-date case, whose value is written in the parameter list.
  That line isn't part of the traceback.

## TDD evidence

**RED** (tests added, `source.py` unchanged): `~/.venvs/tdf-py314/bin/python -m pytest -q tests/test_crowding_source.py -p no:cacheprovider -W error --tb=line`

Selected lines (35 tests failed):

```
      Actual message: "columns raw.csv: expected header ['date', 'hour', 'origin', 'destination', 'riders'], found ['date', 'x', 'origin', 'destination', 'y']"
      Actual message: "station raw.csv: bad origin value 'ZZZZ'"
E   KeyError: 'last_day_complete'
E   Failed: DID NOT RAISE SourceError
FAILED tests/test_crowding_source.py::test_row_errors_do_not_contain_raw_values[columns-rows4-cfg4-QZ7X]
FAILED tests/test_crowding_source.py::test_row_errors_do_not_contain_raw_values[columns-rows6-cfg6-7654321]
FAILED tests/test_crowding_source.py::test_unreadable_file_errors_do_not_contain_raw_values[not_gzip]
FAILED tests/test_crowding_source.py::test_combine_and_write_errors_do_not_contain_raw_values
FAILED tests/test_crowding_source.py::test_failure_at_any_point_never_marks_an_open_month_complete[complete-open]
FAILED tests/test_crowding_source.py::test_failure_between_parquet_and_meta_leaves_the_new_month_rejected
FAILED tests/test_crowding_source.py::test_complete_month_rewritten_as_open_is_rejected_if_the_run_then_fails
FAILED tests/test_crowding_source.py::test_yearly_files_written_without_combine_are_rejected
35 failed, 108 passed in 3.22s
```

These failures were expected: the flags and the `open_day` check didn't exist, and errors
still contained raw values. Many of the failure-point tests first failed with
`KeyError: 'last_day_complete'`, before reaching their main check; the deliberate breaks
below test those checks. The `duplicate`, `missing_date`, `future_date`, `cut_gzip`,
`damaged_gzip` and `not_utf8` cases already passed, because those errors had no raw values.
They guard against later changes.

**GREEN:** `~/.venvs/tdf-py314/bin/python -m pytest -q tests/test_crowding_source.py tests/test_crowding_contract.py -p no:cacheprovider -W error --tb=short`

```
........................................................................ [ 45%]
........................................................................ [ 91%]
.............                                                            [100%]
157 passed in 4.07s
```

(143 source tests, 40 of them new, and 14 contract tests.)

**Full suite, once before committing:** `~/.venvs/tdf-py314/bin/python -m pytest tests --ignore=tests/test_api.py --ignore=tests/assistant -q -p no:cacheprovider`

```
752 passed, 2 skipped, 38 warnings, 80 subtests passed in 68.02s (0:01:08)
```

That is 712 plus 40 new tests, with no new warnings.

**Deliberate breaks:** I made 14 more one-change breaks in a scratch copy, since deleted. All
14 made the tests fail:
- **Flags:** lowered after the parquet file or never; raised before it or never; other
  months' flags lost; a truthy or missing flag accepted
- **`History`:** no `open_day` check; the cutoff's own month checked too
- **Errors:** `from None` inside the `except` block; the library's message kept; the header
  quoted; station codes quoted; the row number ignoring earlier chunks

I didn't repeat the scale check. Compared with the first version, `write_months` makes one
more small `meta.json` write per month. Error row numbers are worked out only when a check
fails.

# Review fix round 1: `7ed4ce2`

Files changed: `crowding/source.py` and `tests/test_crowding_source.py`. The four Minor
findings were left alone, as asked.

## What changed

1. **The reviewer's finding:** reproduced with both files. `_check_header` now reads
   `schema.names` itself and catches `UnicodeDecodeError` there. After that `except` block
   ends, it raises `SourceError("columns <file>: header is not valid UTF-8")`.
2. **A second decoding error, found while checking the other places:** pyarrow decodes a
   wrong-length row *before* calling `invalid_row_handler`. If the row isn't UTF-8, the
   handler never runs and can't catch the error. Python sends the `UnicodeDecodeError` to
   `sys.unraisablehook`, which by default prints "Exception ignored". This happened with
   **both** header settings, including today's `has_header: false`.
   - **Effect:** `normalise` did still raise `SourceError`, but as `unreadable` instead of
     `columns`, because the field count was lost. The printed error showed one bad byte and
     its position. I didn't inspect the hook's exception object. Its `.object` would be the
     row being decoded, so any hook that logs it could expose raw data.
   - **Fix:** removed the callback. For wrong-length rows, Arrow's own `ArrowInvalid` starts
     with `CSV parse error: Expected N columns, got M:`. `_WRONG_LENGTH` matches that
     exact start, and only the two numbers are used in our error. I checked the wording
     with and without a header, in one chunk and several, and with bad bytes. A row whose
     text imitates it did not match, because its message starts differently.
   - **Cost:** this depends on the wording in pyarrow 26.0.0, which is pinned in
     `requirements-lock.txt`. If it changes, the wrong-field-count tests fail (the last
     deliberate break below).
3. `assert_no_raw_value` now also checks `.object` on every linked exception. The new tests
   also check that nothing reaches `sys.unraisablehook`.

As before, the guarantee covers exception messages, attributes and links. It doesn't cover
local variables in traceback frames, which can still hold raw data. Task 8's logs must not
print them.

## Other places that decode raw text

| Place | Result |
| --- | --- |
| Header names (`schema.names`) | Raised `UnicodeDecodeError`. Fixed and tested. |
| Wrong-length rows (pyarrow's row callback) | Raised it where we couldn't catch it. Fixed and tested. |
| Data rows of the right length, with or without a header, in the first or a later chunk | Arrow's check raises `ArrowInvalid`, which becomes `unreadable`. Now tested. |
| `cells.dictionary.to_pylist()` | Arrow has already checked the text. It also rejected surrogates, overlong bytes and code points above U+10FFFF (probed in data rows without a header; not added as tests). |
| `str(e)` on Arrow's error | Bad bytes come back as replacement characters, and no error is raised. It is only used for the match. |
| Gzip | The file is read as bytes, and no text is decoded at this step. |
| `meta.json` (our file, not raw data) | `UnicodeDecodeError` is a `ValueError`, so it already becomes `meta`. Read from the code, not run. |

**Probe:** 17 hand-made files and 2 late-chunk cases, including UTF-16, a byte-order mark and
a NUL byte. I also ran 12,000 randomly damaged small files, half with a header, some gzipped,
with 16 MB or 128-byte chunks. The seed and inputs were the same before and after the fix:

```
before: Counter({'SourceError columns': 8490, 'SourceError unreadable': 3180, '!!! UnicodeDecodeError': 243, 'SourceError station': 87})
        stderr: 1197 "Exception ignored" errors (whole probe, including the hand-made files)
after:  Counter({'SourceError columns': 9873, 'SourceError unreadable': 2040, 'SourceError station': 87})
        stderr: 0 lines
```

After the fix, every damaged file raised `SourceError`, and so did every hand-made file
except the valid one with a byte-order mark, which loads correctly. This is strong
evidence, not proof. If a file has both a bad header and bad data in the first chunk, Arrow
can fail on the data before we see the header. I expect that file to be `unreadable`; I
didn't test it on purpose.

**A hang in the probe script:** two probe runs got stuck. Both were piped through
`| cut | head`, which closes the pipe early. I stopped the first run. In the second, the last
saved input was the final one, and the process was idle. A third piped run, with progress
markers, finished all 12,000 parses and printed its result to the buffer, but never reached
the marker after its final flush. It did end, but I can't tell if it ended by itself or if
its 25 s watchdog stopped it. The four runs on the old code without a pipe all finished, and
so did the one after the fix. This points to the probe's exit with a closed pipe, not to the
reader. **I didn't find the exact cause:** a native stack sample failed, and I didn't repeat
a piped run after the fix.

## TDD evidence

**RED** (tests added, `source.py` unchanged): `~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_source.py -q -W error -p no:cacheprovider --tb=line`

Selected lines:

```
E   AssertionError: Regex pattern did not match.
      Expected regex: '^columns '
      Actual message: 'unreadable raw.csv: cannot read the file (ArrowInvalid)'
FAILED tests/test_crowding_source.py::test_non_utf8_header_is_columns[0-missing_header]
FAILED tests/test_crowding_source.py::test_non_utf8_header_is_columns[0-latin1_header]
FAILED tests/test_crowding_source.py::test_non_utf8_header_is_columns[1-missing_header]
FAILED tests/test_crowding_source.py::test_non_utf8_header_is_columns[1-latin1_header]
FAILED tests/test_crowding_source.py::test_non_utf8_data_rows_are_source_errors[short-no_header-16777216]
FAILED tests/test_crowding_source.py::test_non_utf8_data_rows_are_source_errors[long-header-256]
12 failed, 147 passed in 2.92s
```

The four header cases (both files, with and without a data row after the header) and the
eight wrong-length cases failed. I shortened the output, so the header tests' own error lines
aren't shown. The probe, run before the tests were written, shows that error:

```
missing hdr bad byte         !!! UnicodeDecodeError 'utf-8' codec can't decode byte 0xff in position 4: invalid start byte obj=b'MONT\xff'
latin1 hdr                   !!! UnicodeDecodeError 'utf-8' codec can't decode byte 0xe9 in position 3: invalid continuation byte obj=b'rid\xe9rs'
```

The four right-length cases already passed and guard against later changes.

**GREEN, just before committing:** `~/.venvs/tdf-py314/bin/python -m pytest tests/test_crowding_source.py -W error -p no:cacheprovider -q`

```
........................................................................ [ 45%]
........................................................................ [ 90%]
...............                                                          [100%]
159 passed in 3.11s
```

(143 existing tests and 16 new ones. I didn't rerun the full suite, as you said.)

**Deliberate breaks** in a scratch copy, all caught:

```
KILLED   raise inside except, from None | 4 failed, 155 passed in 4.36s
KILLED   only added to the outer tuple | 4 failed, 155 passed in 3.99s
KILLED   library message kept | 1 failed, 158 passed in 6.31s
KILLED   field counts not recognised | 13 failed, 146 passed in 4.88s
```

**Scratch files left behind:** a safety check blocked my cleanup command because it ran `rm`
on paths starting with a shell variable (`$S/*.txt`). Nothing in that command ran, so I left
the probe files and the `fix1.*` test copy in the session's scratch folder. They contain
only made-up data and copies of repo files, and nothing was left in the repo.
