"""Saved forecasts, their scores and the serving pointer, in the crowding bucket.

Bucket layout (spec section 9). Every object is create-only, apart from the two
`serving/` pointers, which are written under a generation check:

    forecasts/<type>/<YYYY-MM>/<id>/   FORECAST_FILES, then manifest.sha256, then
                                       manifest.json last
    backtests/<YYYY-MM>/<id>/          the same files, with kind "backtest"
    scores/<id>/<content sha256>.json  one score per forecast and data version
    serving/tables/<id>.json           a byte copy of a served table.json
    serving/current.json               {"tables": [{"object", "sha256", "first_date",
                                       "last_date"}]}, sorted, with no overlapping dates
    serving/scorecard.json             `build_scorecard`

A forecast ID (ruling R6) is unique across the whole bucket, because its scores are
filed under the ID alone. A folder without `manifest.json`, or failing any check, is
never loaded, so it is never scored or served. A retry uses a new ID.

Fail closed (ruling R65): `load_forecasts` returns the folders it skipped as well, and
`official` raises `OfficialUnknown` for a month whose `forecasts/month_ahead/<month>/`
holds a folder that has `manifest.json` but fails a check, since that folder may be the
official one. A folder with no `manifest.json` is a save that never finished (the
manifest is written last) and blocks nothing.

Anything read back from the bucket is parsed defensively: a malformed object is skipped
(and logged as one JSON line, without its contents) or listed as unreadable, and never
stops a whole call.

**Manifest** (`MANIFEST_KEYS`, all required):

- `version` 1; `forecast_id`, which must equal `table.forecast_id` of `table.json`;
  `kind` ("forecast" or "backtest"); `forecast_type` ("month_ahead" or "refreshed");
  `month` (YYYY-MM, every target date is in it); `cutoff` (YYYY-MM-DD, the table's
  `data_through`); `created_at` (UTC, YYYY-MM-DDTHH:MM:SSZ, the table's own and the
  ID's timestamp); `target_dates` (sorted ISO dates, the table's day_types keys).
- `method` ("stations" or "baseline", the table's), `method_settings` (object),
  `code_commit` (text), `input_hashes` (object).
- `gtfs`: exactly `feed_sha256`, `published_on` (may be null), `valid_from` and
  `valid_to`, copied from `network.json` (the Network object doesn't expose them).
  `network_sha256` is the sha256 of `network.json` and the table's `network_sha256`.
- `files`: the sha256 of each of `FORECAST_FILES`, and no other names.
- `corrects` and `reason`: both null, or the ID of a saved month-ahead forecast for
  the same month and a non-empty reason. Only a month-ahead forecast can be a
  correction.

`manifest.sha256` holds `"<sha256 of manifest.json>  manifest.json\\n"`.

**Score** (`save_score(store, forecast, score)` input; `SCORE_KEYS`, all required):

    {"forecast_id": ID, "month": "YYYY-MM",
     "data": {"raw_sha256", "content_sha256", "body_sha256", "last_day_complete",
              optional "next_raw_sha256"},
     "network_sha256": the forecast's own saved network,
     "scored_at": "YYYY-MM-DDTHH:MM:SSZ",
     "days": every day scored, sorted,
     "live": {"days": [...], "metrics": {...}} or null,
     "backtest": {"days": [...], "metrics": {...}} or null}

`data` is the month's `source.MonthInfo` and the raw upload's sha256. When the month's
last day is complete, `next_raw_sha256` may also name the next month's upload, which
holds that day's 12-3 AM trips (ruling R74); it is refused while the last day is open,
and must be a sha256 in lower-case hex, checked on save and on read. `days` must be
the forecast's target days, less the month's last day while it is open
(`last_day_complete` false). `live` holds exactly the scored days that hadn't begun
(03:00 Pacific) when the forecast was saved, `live_days(forecast, forecast.saved_at)`,
and `backtest` the rest; an empty row is null, so a backtest forecast has no `live`
row (ruling R64). `metrics` is a JSON object whose values are finite numbers (not
true/false) or objects of the same, at most `METRIC_DEPTH` levels deep; never combined
across the two rows. The saved score adds `version`, `status`, `left_out` (target days
not scored) and `forecast` (`FORECAST_INFO`, from the manifest).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from crowding.contract import SERVICE_DAY_START_HOUR, month_days
from crowding.table import FORECAST_TYPES, METHODS, forecast_id, read_cuts, table_bytes
from machine_learning_files.cloud_store import PreconditionFailed, Store

PT = ZoneInfo("America/Los_Angeles")
VERSION = 1
KINDS = ("forecast", "backtest")
FORECAST_FILES = ("method_stations.parquet", "method_sections.parquet",
                  "baseline_stations.parquet", "baseline_sections.parquet",
                  "thresholds.json", "table.json", "network.json")
MANIFEST = "manifest.json"
MANIFEST_SHA = "manifest.sha256"
MANIFEST_KEYS = ("version", "forecast_id", "kind", "forecast_type", "month", "cutoff",
                 "created_at", "target_dates", "method", "method_settings", "code_commit",
                 "input_hashes", "gtfs", "network_sha256", "files", "corrects", "reason")
GTFS_KEYS = ("feed_sha256", "published_on", "valid_from", "valid_to")
SCORE_KEYS = ("forecast_id", "month", "data", "network_sha256", "scored_at", "days",
              "live", "backtest")
DATA_KEYS = ("raw_sha256", "content_sha256", "body_sha256", "last_day_complete")
NEXT_RAW = "next_raw_sha256"    # optional in `data` (ruling R74)
FORECAST_INFO = ("kind", "forecast_type", "method", "cutoff", "corrects", "reason",
                 "created_at")
METRIC_DEPTH = 4
SAVED_SCORE_DEPTH = 16          # a saved score is about 6 deep; anything past this is refused
CLOCK_SKEW = timedelta(minutes=5)
STATUSES = ("original", "completed", "revised")
CURRENT = "serving/current.json"
SCORECARD = "serving/scorecard.json"
TABLES = "serving/tables/"

SavedAt = Callable[[Store, str], datetime]

log = logging.getLogger(__name__)

_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
_SHA = re.compile(r"[0-9a-f]{64}")
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_TABLE_OBJECT = re.compile(r"serving/tables/([0-9]{8}T[0-9]{6}Z-[0-9a-f]{8})\.json")
_ENTRY_KEYS = ("object", "sha256", "first_date", "last_date")


def _note(level: int, **fields) -> None:
    """One JSON object per line. Callers never pass file contents."""
    log.log(level, json.dumps(fields, sort_keys=True))


def _checked(check: Callable, *args):
    """Run a pure check or parse. Any failure, whatever its type, becomes ValueError,
    so malformed input can't escape as TypeError, RecursionError and the like.
    MemoryError still propagates. Never wrap store calls in this: an I/O error must
    not look like a bad object."""
    try:
        return check(*args)
    except MemoryError:
        raise
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"malformed input ({type(e).__name__})") from None


def _detail(error: ValueError) -> str:
    """A log-safe description: our own message, or only the type of anything else."""
    return str(error)[:200] if type(error) is ValueError else type(error).__name__


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(payload: dict) -> bytes:
    """Canonical JSON: sorted keys, 2-space indent, a final newline, no NaN."""
    return (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False)
            + "\n").encode("utf-8")


def _date(value: object, name: str) -> date:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ValueError(f"{name} must be a date, as YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be a date, as YYYY-MM-DD") from None


def _stamp(value: object, name: str) -> datetime:
    message = f"{name} must be UTC, as YYYY-MM-DDTHH:MM:SSZ"
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        raise ValueError(message)
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError(message) from None


def _hex(value: object, name: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError(f"{name} must be a sha256 in lower-case hex")
    return value


def _forecast_id(value: object, name: str = "forecast_id") -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{name} must look like YYYYMMDDTHHMMSSZ-<8 hex>")
    return value


def _days(value: object, name: str) -> list[date]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{name} must be a list of at least one date")
    days = [_date(v, f"every day in {name}") for v in value]
    if any(a >= b for a, b in zip(days, days[1:])):
        raise ValueError(f"{name} must be sorted, with no day twice")
    return days


def _month_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


# --- Save times and live days -----------------------------------------------------


def gcs_saved_at(bucket_name: str) -> SavedAt:
    """A SavedAt that reads each object's GCS `time_created` (ruling R7).

    `ObjInfo` has only `updated`, which metadata changes also move, so the creation
    time is read with google-cloud-storage, imported on first use. The store passed in
    must be a GcsStorage for the same bucket.
    """
    state: dict = {}

    def saved_at(store: Store, name: str) -> datetime:
        if getattr(store, "bucket_name", None) != bucket_name:
            raise ValueError(f"this SavedAt reads gs://{bucket_name} only")
        if "bucket" not in state:
            from google.cloud import storage   # lazy: tests and dev need no google libs
            state["bucket"] = storage.Client().bucket(bucket_name)
        blob = state["bucket"].get_blob(name)
        if blob is None:
            raise FileNotFoundError(f"no such object: {name}")
        created = blob.time_created
        if not isinstance(created, datetime) or created.tzinfo is None:
            raise ValueError(f"{name} has no creation time")
        return created

    return saved_at


def day_started(day: date, at: datetime) -> bool:
    """Whether service day `day` had begun at `at`: 03:00 Pacific, daylight saving
    included. `at` must carry a time zone."""
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("the time must carry a time zone")
    start = datetime.combine(day, time(SERVICE_DAY_START_HOUR), tzinfo=PT)
    # Compare instants: two datetimes with the same tzinfo would compare wall times.
    return at.astimezone(timezone.utc) >= start.astimezone(timezone.utc)


# --- Forecasts ----------------------------------------------------------------------


@dataclass(frozen=True)
class ForecastBundle:
    manifest: dict
    files: dict[str, bytes]


@dataclass(frozen=True)
class SavedForecast:
    forecast_id: str
    manifest: dict
    saved_at: datetime     # the latest creation time among its objects


@dataclass(frozen=True)
class SkippedFolder:
    """A folder (or stray object) that `load_forecasts` passed over. `complete` is true
    when it is a folder holding `manifest.json`, so it may have been loadable once."""
    folder: str
    reason: str
    complete: bool
    detail: str = ""


class LoadedForecasts(list):
    """`load_forecasts`' result: a list of SavedForecast, plus `skipped`, a tuple of
    SkippedFolder. Filtering or slicing gives a plain list without `skipped`; pass the
    object itself to `official` and `build_scorecard`."""

    def __init__(self, forecasts=(), skipped=()) -> None:
        super().__init__(forecasts)
        self.skipped: tuple[SkippedFolder, ...] = tuple(skipped)


class OfficialUnknown(ValueError):
    """The month's official forecast can't be told: a complete month-ahead folder for
    it fails a check. Stop for a human; never pick another."""


def forecast_folder(manifest: dict) -> str:
    """`forecasts/<type>/<YYYY-MM>/<id>/`, or `backtests/<YYYY-MM>/<id>/`."""
    if manifest["kind"] == "backtest":
        return f"backtests/{manifest['month']}/{manifest['forecast_id']}/"
    return f"forecasts/{manifest['forecast_type']}/{manifest['month']}/{manifest['forecast_id']}/"


def _check_manifest(m: object) -> None:
    if not isinstance(m, dict) or set(m) != set(MANIFEST_KEYS):
        raise ValueError(f"the manifest must have exactly these keys: {', '.join(MANIFEST_KEYS)}")
    if type(m["version"]) is not int or m["version"] != VERSION:
        raise ValueError(f"manifest version must be {VERSION}")
    fid = _forecast_id(m["forecast_id"])
    if m["kind"] not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if m["forecast_type"] not in FORECAST_TYPES:
        raise ValueError(f"forecast_type must be one of {', '.join(FORECAST_TYPES)}")
    if not isinstance(m["month"], str) or not _MONTH.fullmatch(m["month"]):
        raise ValueError("month must be YYYY-MM")
    _date(m["cutoff"], "cutoff")
    created = _stamp(m["created_at"], "created_at")
    if fid[:16] != f"{created:%Y%m%dT%H%M%SZ}":
        raise ValueError("forecast_id must start with created_at")
    days = _days(m["target_dates"], "target_dates")
    if any(_month_of(d) != m["month"] for d in days):
        raise ValueError(f"every target date must be in {m['month']}")
    if m["method"] not in METHODS:
        raise ValueError(f"method must be one of {', '.join(METHODS)}")
    for key in ("method_settings", "input_hashes"):
        if not isinstance(m[key], dict):
            raise ValueError(f"{key} must be an object")
    if not isinstance(m["code_commit"], str) or not m["code_commit"]:
        raise ValueError("code_commit must be text")
    if not isinstance(m["gtfs"], dict) or set(m["gtfs"]) != set(GTFS_KEYS):
        raise ValueError(f"gtfs must have exactly these keys: {', '.join(GTFS_KEYS)}")
    _hex(m["network_sha256"], "network_sha256")
    if not isinstance(m["files"], dict) or set(m["files"]) != set(FORECAST_FILES):
        raise ValueError(f"files must list exactly: {', '.join(FORECAST_FILES)}")
    for name, digest in m["files"].items():
        _hex(digest, f"the hash of {name}")
    corrects, reason = m["corrects"], m["reason"]
    if (corrects is None) != (reason is None):
        raise ValueError("a correction needs both corrects and reason")
    if corrects is not None:
        if _forecast_id(corrects, "corrects") == fid:
            raise ValueError("a forecast can't correct itself")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be text")
        if m["kind"] != "forecast" or m["forecast_type"] != "month_ahead":
            raise ValueError("only a month-ahead forecast can be a correction")


def _check_table(raw: bytes, expected_id: str) -> dict:
    """Parse a saved table: canonical bytes, and `table.forecast_id` recomputed."""
    try:
        table = json.loads(raw)
    except ValueError:
        raise ValueError("table.json is not JSON") from None
    if not isinstance(table, dict):
        raise ValueError("table.json is not a JSON object")
    try:
        recomputed = forecast_id(table)
        canonical = table_bytes(table)
    except (KeyError, TypeError, ValueError):
        raise ValueError("table.json is not a serving table") from None
    if canonical != raw:
        raise ValueError("table.json is not in table_bytes form")
    if not (table.get("forecast_id") == recomputed == expected_id):
        raise ValueError("table.json's forecast_id doesn't match its content or the manifest")
    return table


def _check_bundle(bundle: ForecastBundle) -> None:
    m = bundle.manifest
    _check_manifest(m)
    if not isinstance(bundle.files, dict) or set(bundle.files) != set(FORECAST_FILES):
        raise ValueError(f"a forecast has exactly these files: {', '.join(FORECAST_FILES)}")
    for name, data in bundle.files.items():
        if not isinstance(data, bytes) or _sha(data) != m["files"][name]:
            raise ValueError(f"{name} doesn't match its hash in the manifest")
    if _sha(bundle.files["network.json"]) != m["network_sha256"]:
        raise ValueError("network.json doesn't match network_sha256")
    try:
        network = json.loads(bundle.files["network.json"])
        gtfs = {key: network[key] for key in GTFS_KEYS}
    except (ValueError, TypeError, KeyError):
        raise ValueError("network.json lacks its schedule details") from None
    if gtfs != m["gtfs"]:
        raise ValueError("gtfs doesn't match network.json")
    table = _check_table(bundle.files["table.json"], m["forecast_id"])
    expected = {"created_at": m["created_at"], "forecast_type": m["forecast_type"],
                "method": m["method"], "data_through": m["cutoff"],
                "network_sha256": m["network_sha256"]}
    for key, value in expected.items():
        if table.get(key) != value:
            raise ValueError(f"table.json's {key} doesn't match the manifest")
    if not isinstance(table.get("day_types"), dict) or sorted(table["day_types"]) != m["target_dates"]:
        raise ValueError("table.json's days don't match target_dates")
    try:
        cuts = json.loads(bundle.files["thresholds.json"])
    except ValueError:
        raise ValueError("thresholds.json is not JSON") from None
    if not isinstance(cuts, dict) or not isinstance(table.get("sections"), list):
        raise ValueError("thresholds.json must map each table section to its thresholds")
    read_cuts(cuts, table["sections"])


def _list_folders(store: Store) -> tuple[dict[str, list[str]], list[str]]:
    """Every forecast folder (`.../<id>/`) with its object names, and every stray
    object under `forecasts/` or `backtests/` that isn't inside a folder."""
    folders: dict[str, list[str]] = {}
    stray: list[str] = []
    for prefix, depth in (("forecasts/", 4), ("backtests/", 3)):
        for obj in store.list(prefix):
            parts = obj.name.split("/")
            if len(parts) > depth:
                folders.setdefault("/".join(parts[:depth]) + "/", []).append(obj.name)
            else:
                stray.append(obj.name)
    return folders, stray


def _ids(folders) -> dict[str, list[str]]:
    """Each forecast ID and the real folders it appears in."""
    found: dict[str, list[str]] = {}
    for folder in sorted(folders):
        found.setdefault(folder.split("/")[-2], []).append(folder)
    return found


def _folder_ids(store: Store) -> dict[str, list[str]]:
    """Each forecast ID in the bucket and the folders it appears in. Stray objects
    that aren't inside a folder don't count."""
    return _ids(_list_folders(store)[0])


def _manifest_sha_line(manifest_bytes: bytes) -> bytes:
    return f"{_sha(manifest_bytes)}  {MANIFEST}\n".encode()


def save_forecast(store: Store, forecast: ForecastBundle) -> str:
    """Save a forecast's files, then `manifest.sha256`, then `manifest.json` last, each
    create-only. Returns the ID.

    Raises PreconditionFailed, writing nothing, if the ID is already used anywhere in
    the bucket, even by a partial folder; this is checked right after the manifest,
    before the files. Raises ValueError, writing nothing, if any check fails.
    """
    if not isinstance(forecast, ForecastBundle):
        raise ValueError("save_forecast takes a ForecastBundle")
    m = forecast.manifest
    _checked(_check_manifest, m)
    fid = m["forecast_id"]
    ids = _folder_ids(store)
    if fid in ids:   # before the file checks: an ID in use is refused whatever the files
        raise PreconditionFailed(f"forecast {fid} already exists in {ids[fid][0]}")
    _checked(_check_bundle, forecast)
    if m["corrects"] is not None:
        target = f"forecasts/month_ahead/{m['month']}/{m['corrects']}/"
        if ids.get(m["corrects"]) != [target] or store.read_bytes(target + MANIFEST) is None:
            raise ValueError("corrects must name a saved month-ahead forecast for the same month")
    folder = forecast_folder(m)
    manifest_bytes = _json_bytes(m)
    for name in FORECAST_FILES:
        store.write_bytes(folder + name, forecast.files[name], if_generation_match=0)
    store.write_bytes(folder + MANIFEST_SHA, _manifest_sha_line(manifest_bytes),
                      if_generation_match=0)
    store.write_bytes(folder + MANIFEST, manifest_bytes, if_generation_match=0)
    _note(logging.INFO, event="forecast_saved", forecast_id=fid, folder=folder)
    return fid


class _Skip(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def _load_folder(store: Store, folder: str, names: list[str]) -> dict:
    """Read and check one folder. Returns the manifest, or raises _Skip."""
    inside = {name[len(folder):] for name in names}
    if MANIFEST not in inside:
        raise _Skip("incomplete")        # the manifest is written last: a save that stopped
    expected = set(FORECAST_FILES) | {MANIFEST, MANIFEST_SHA}
    if inside - expected:
        raise _Skip("unexpected_files")
    if inside != expected:
        raise _Skip("missing_files")
    contents = {}
    for name in sorted(expected):        # store I/O stays outside the checks below
        found = store.read_bytes(folder + name)
        if found is None:
            raise _Skip("missing_files")
        contents[name] = found[0]
    if contents[MANIFEST_SHA] != _manifest_sha_line(contents[MANIFEST]):
        raise _Skip("manifest_hash")
    try:
        manifest = _checked(json.loads, contents[MANIFEST])
        _checked(_check_manifest, manifest)
    except ValueError as e:
        raise _Skip("bad_manifest", _detail(e)) from None
    if forecast_folder(manifest) != folder:
        raise _Skip("wrong_folder")
    if any(_sha(contents[name]) != manifest["files"][name] for name in FORECAST_FILES):
        raise _Skip("file_hash")
    try:
        _checked(_check_bundle,
                 ForecastBundle(manifest, {n: contents[n] for n in FORECAST_FILES}))
    except ValueError as e:
        raise _Skip("invalid", _detail(e)) from None
    return manifest


def load_forecasts(store: Store, saved_at: SavedAt) -> LoadedForecasts:
    """Every complete, valid saved forecast and backtest, by save time then ID, as a
    LoadedForecasts: a list, with the folders passed over in `.skipped`.

    A folder is skipped, and logged as one JSON line, if it has no manifest
    (`incomplete`), any object it shouldn't have, a missing file, a failed hash or
    check, or an ID that another folder also uses. An object under `forecasts/` or
    `backtests/` that isn't inside a folder is skipped as `stray_object` and doesn't
    count towards any ID. `saved_at` is the latest creation time among the folder's
    objects. Store errors propagate; malformed contents never do.
    """
    folders, stray = _list_folders(store)
    ids = _ids(folders)
    skipped: list[SkippedFolder] = []

    def skip(folder: str, reason: str, complete: bool, detail: str = "") -> None:
        fields = {"detail": detail} if detail else {}
        _note(logging.WARNING, event="forecast_skipped", folder=folder, reason=reason,
              **fields)
        skipped.append(SkippedFolder(folder, reason, complete, detail))

    for name in sorted(stray):
        skip(name, "stray_object", False)
    found = []
    for folder, names in sorted(folders.items()):
        complete = folder + MANIFEST in names
        try:
            if len(ids[folder.split("/")[-2]]) > 1:
                raise _Skip("duplicate_id")
            manifest = _load_folder(store, folder, names)
        except _Skip as e:
            skip(folder, e.reason, complete, e.detail)
            continue
        when = max(saved_at(store, name) for name in names)
        found.append(SavedForecast(manifest["forecast_id"], manifest, when))
    return LoadedForecasts(sorted(found, key=lambda f: (f.saved_at, f.forecast_id)),
                           skipped)


def read_file(store: Store, forecast: SavedForecast, name: str) -> bytes:
    """One of a saved forecast's files, checked against its manifest hash. A table is
    also checked with `table.forecast_id`. Raises ValueError on any mismatch."""
    if name not in FORECAST_FILES:
        raise ValueError(f"{name} is not a forecast file")
    found = store.read_bytes(forecast_folder(forecast.manifest) + name)
    if found is None or _sha(found[0]) != forecast.manifest["files"][name]:
        raise ValueError(f"{name} of {forecast.forecast_id} is missing or changed")
    if name == "table.json":
        _check_table(found[0], forecast.forecast_id)
    return found[0]


def live_days(f: SavedForecast, saved_at: datetime) -> list[date]:
    """The target days that hadn't begun (03:00 Pacific) at `saved_at`. A backtest has
    none. Every other target day is scored only as a backtest."""
    days = [date.fromisoformat(d) for d in f.manifest["target_dates"]]
    started = [day_started(d, saved_at) for d in days]   # checks saved_at even for backtests
    if f.manifest["kind"] == "backtest":
        return []
    return [d for d, begun in zip(days, started) if not begun]


def official(forecasts: list[SavedForecast], month: str) -> SavedForecast | None:
    """The first-saved month-ahead forecast (kind forecast) for `month` that covers
    every day of it and isn't a correction. Later saves, corrections and backtests
    never replace it.

    Raises OfficialUnknown (a ValueError) if `forecasts.skipped` (from
    `load_forecasts`) holds a complete folder under `forecasts/month_ahead/<month>/`:
    that folder could be the official one, so no other may be chosen (ruling R65).
    Pass `load_forecasts`' result itself; a plain list carries no skipped folders.
    """
    whole = [d.isoformat() for d in month_days(month)]
    prefix = f"forecasts/month_ahead/{month}/"
    blocked = sorted(s.folder for s in getattr(forecasts, "skipped", ())
                     if s.complete and s.folder.startswith(prefix))
    if blocked:
        raise OfficialUnknown(f"the official forecast for {month} is unknown: "
                              f"{blocked[0]} has a manifest but fails a check")
    candidates = [f for f in forecasts
                  if f.manifest["kind"] == "forecast"
                  and f.manifest["forecast_type"] == "month_ahead"
                  and f.manifest["month"] == month
                  and f.manifest["corrects"] is None
                  and f.manifest["target_dates"] == whole]
    return min(candidates, key=lambda f: (f.saved_at, f.forecast_id), default=None)


# --- Scores -------------------------------------------------------------------------


def _verify_saved(store: Store, forecast: SavedForecast) -> None:
    """Re-run every check `load_forecasts` runs on the forecast's folder, and require
    the saved manifest to be the one given. Raises ValueError."""
    if not isinstance(forecast, SavedForecast):
        raise ValueError("save_score takes a SavedForecast from load_forecasts")
    manifest = forecast.manifest
    _checked(_check_manifest, manifest)
    fid = forecast.forecast_id
    if manifest["forecast_id"] != fid:
        raise ValueError("the forecast's ID isn't its manifest's")
    folder = forecast_folder(manifest)
    if _folder_ids(store).get(fid) != [folder]:
        raise ValueError(f"forecast {fid} isn't saved in exactly one folder, {folder}")
    names = [obj.name for obj in store.list(folder)]
    try:
        saved = _load_folder(store, folder, names)
    except _Skip as e:
        raise ValueError(f"forecast {fid} fails its folder check: {e.reason}") from None
    if saved != manifest:
        raise ValueError(f"forecast {fid} isn't the one saved in {folder}")


def _check_metrics(value: object, name: str, depth: int = 1) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    if depth > METRIC_DEPTH:
        raise ValueError(f"{name} may nest at most {METRIC_DEPTH} levels")
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"{name} keys must be text")
        if isinstance(item, dict):
            _check_metrics(item, name, depth + 1)
        elif isinstance(item, bool) or not isinstance(item, (int, float)) or (
                isinstance(item, float) and not math.isfinite(item)):
            raise ValueError(f"{name} must hold only finite numbers, or objects of them")


def _check_row(row: object, name: str) -> list[date]:
    if row is None:
        return []
    if not isinstance(row, dict) or set(row) != {"days", "metrics"}:
        raise ValueError(f"{name} must be null or have exactly days and metrics")
    _check_metrics(row["metrics"], f"{name} metrics")
    return _days(row["days"], f"{name} days")


def _data_keys(data: object) -> bool:
    """Whether `data` has exactly DATA_KEYS, or those and NEXT_RAW."""
    return isinstance(data, dict) and set(data) - {NEXT_RAW} == set(DATA_KEYS)


def _check_score(score: object, forecast: SavedForecast) -> list[date]:
    """Check a score against its saved forecast. Returns the target days left out."""
    manifest = forecast.manifest
    if not isinstance(score, dict) or set(score) != set(SCORE_KEYS):
        raise ValueError(f"a score must have exactly these keys: {', '.join(SCORE_KEYS)}")
    if score["forecast_id"] != forecast.forecast_id:
        raise ValueError("the score is for another forecast")
    if forecast.saved_at < _stamp(manifest["created_at"], "created_at") - CLOCK_SKEW:
        raise ValueError("the forecast's save time is before it was made")
    data = score["data"]
    if not _data_keys(data):
        raise ValueError(f"data must have exactly these keys: {', '.join(DATA_KEYS)}, "
                         f"and optionally {NEXT_RAW}")
    for key in ("raw_sha256", "content_sha256", "body_sha256"):
        _hex(data[key], key)
    if not isinstance(data["last_day_complete"], bool):
        raise ValueError("last_day_complete must be true or false")
    if NEXT_RAW in data:
        _hex(data[NEXT_RAW], NEXT_RAW)
        if not data["last_day_complete"]:
            raise ValueError(f"{NEXT_RAW} is only for a month whose last day is complete")
    _stamp(score["scored_at"], "scored_at")
    if score["month"] != manifest["month"]:
        raise ValueError("the score's month isn't the forecast's")
    if score["network_sha256"] != manifest["network_sha256"]:
        raise ValueError("a forecast is scored with its own saved network only")
    days = _days(score["days"], "days")
    targets = [date.fromisoformat(d) for d in manifest["target_dates"]]
    last = month_days(manifest["month"])[-1]
    expected = [d for d in targets if data["last_day_complete"] or d != last]
    if days != expected:
        raise ValueError("days must be the target days, less the month's last day "
                         "while it is open")
    live, backtest = _check_row(score["live"], "live"), _check_row(score["backtest"], "backtest")
    if set(live) & set(backtest) or sorted(live + backtest) != days:
        raise ValueError("live and backtest must split days between them")
    if live and manifest["kind"] == "backtest":
        raise ValueError("a backtest has no live days")
    scored = set(days)
    not_begun = [d for d in live_days(forecast, forecast.saved_at) if d in scored]
    if live != not_begun or backtest != [d for d in days if d not in set(not_begun)]:
        raise ValueError("live must be exactly the scored days that hadn't begun when the "
                         "forecast was saved, and backtest the rest")
    return [d for d in targets if d not in scored]


def _status(new: dict, earlier: list[dict]) -> str:
    """original, completed or revised (see the module docstring and the brief)."""
    if not earlier:
        return "original"
    body = new["data"]["body_sha256"]
    same_body = [s["data"] for s in earlier if s["data"]["body_sha256"] == body]
    if (new["data"]["last_day_complete"]
            and any(not d["last_day_complete"] for d in same_body)
            and not any(d["last_day_complete"] for d in same_body)):
        return "completed"
    return "revised"


def save_score(store: Store, forecast: SavedForecast, score: dict) -> str | None:
    """Save a score of `forecast` (from `load_forecasts`) as
    `scores/<forecast_id>/<content_sha256>.json`, create-only (ruling R64).

    The forecast's folder is checked again in full first (every file's hash, the
    manifest and its hash, and an ID used by no other folder), and its saved manifest
    must be `forecast.manifest`. `forecast.saved_at` may not be more than CLOCK_SKEW
    before the manifest's `created_at`. The live row must be exactly the scored days in
    `live_days(forecast, forecast.saved_at)`, the backtest row the rest.

    Returns the object name, or None if that data version is already scored. The first
    score is `original`; a later one that only adds the month's open last day (same
    body_sha256) is `completed`; any other new hash is `revised`. Raises ValueError,
    writing nothing, if the forecast, the score or an earlier score for the forecast
    fails a check.
    """
    _verify_saved(store, forecast)
    fid = forecast.forecast_id
    manifest = forecast.manifest
    left_out = _checked(_check_score, score, forecast)
    folder = f"scores/{fid}/"
    name = f"{folder}{score['data']['content_sha256']}.json"
    earlier = []
    for obj in store.list(folder):
        if obj.name == name:
            return None
        found = store.read_bytes(obj.name)
        try:
            earlier.append(_read_saved_score(found[0] if found else b"", obj.name))
        except ValueError:
            raise ValueError(f"an earlier score can't be read: {obj.name}") from None
    stored = {**score, "version": VERSION, "status": _status(score, earlier),
              "left_out": [d.isoformat() for d in left_out],
              "forecast": {key: manifest[key] for key in FORECAST_INFO}}
    content = _json_bytes(stored)
    store.write_bytes(name, content, if_generation_match=0)
    _note(logging.INFO, event="score_saved", object=name, status=stored["status"])
    return name


def _depth_within(value: object, limit: int) -> bool:
    """Whether `value` nests objects and lists at most `limit` deep. No recursion, so a
    deep value can't overflow the stack."""
    level = [value]
    for _ in range(limit + 1):
        level = [child for item in level if isinstance(item, (dict, list))
                 for child in (item.values() if isinstance(item, dict) else item)]
        if not level:
            return True
    return False


def _parse_saved_score(raw: bytes, name: str) -> dict:
    score = json.loads(raw)
    # Whatever is read must be publishable: a fixed nesting cap (the encoder's own limit
    # depends on the machine's stack), then a re-encode, which refuses NaN and Infinity.
    if not _depth_within(score, SAVED_SCORE_DEPTH):
        raise ValueError("a saved score nests too deep")
    _json_bytes(score)
    if not isinstance(score, dict) or score.get("status") not in STATUSES:
        raise ValueError("not a saved score")
    fid = _forecast_id(score.get("forecast_id"))
    if not isinstance(score.get("month"), str) or not _MONTH.fullmatch(score["month"]):
        raise ValueError("not a saved score")
    _stamp(score.get("scored_at"), "scored_at")
    data = score.get("data")
    if not _data_keys(data):
        raise ValueError("not a saved score")
    if NEXT_RAW in data:
        _hex(data[NEXT_RAW], NEXT_RAW)
    if name != f"scores/{fid}/{_hex(data['content_sha256'], 'content_sha256')}.json":
        raise ValueError("a score is filed under the wrong name")
    info = score.get("forecast")
    if not isinstance(info, dict) or set(info) != set(FORECAST_INFO):
        raise ValueError("not a saved score")
    return score


def _read_saved_score(raw: bytes, name: str) -> dict:
    """A saved score read back, checked enough to file, sort and publish it again.
    Raises ValueError for anything malformed, nested past SAVED_SCORE_DEPTH, or holding
    NaN or Infinity."""
    return _checked(_parse_saved_score, raw, name)


def build_scorecard(store: Store, *, forecasts: list[SavedForecast]) -> dict:
    """Every loaded forecast and every saved score, by target month.

    `forecasts` is required: pass `load_forecasts`' result itself, so its skipped
    folders count. Returns `{"version": 1, "months": {month: [entry]}, "unreadable":
    [object names]}`. An entry is `{"forecast_id", "kind", "forecast_type", "method",
    "cutoff", "corrects", "reason", "created_at", "official", "waiting_for_data",
    "scores": [saved score]}`:

    - Each loaded forecast has an entry, with `scores: []` and `waiting_for_data: true`
      until its first score is saved.
    - Scores whose forecast no longer loads keep an entry (details from the newest
      score), with `official` false. Nothing is filtered: bad scores stay, and a score
      file that can't be read is listed in `unreadable`.
    - `official` is null for every entry of a month whose official forecast is unknown
      (`OfficialUnknown`); otherwise true for the official forecast only.

    The official forecast comes first, then entries by creation time and ID. Scores go
    by `scored_at` and name, and keep their live and backtest rows apart.
    """
    by_forecast: dict[str, list[tuple[str, dict]]] = {}
    unreadable = []
    for obj in store.list("scores/"):
        found = store.read_bytes(obj.name)
        try:
            score = _read_saved_score(found[0] if found else b"", obj.name)
        except ValueError:
            unreadable.append(obj.name)
            continue
        by_forecast.setdefault(score["forecast_id"], []).append((obj.name, score))
    loaded = {f.forecast_id: f for f in forecasts}
    months: dict[str, list[dict]] = {}
    for fid in sorted(set(loaded) | set(by_forecast)):
        named = sorted(by_forecast.get(fid, []), key=lambda ns: (ns[1]["scored_at"], ns[0]))
        scores = [s for _, s in named]
        if fid in loaded:
            manifest = loaded[fid].manifest
            info, month = {key: manifest[key] for key in FORECAST_INFO}, manifest["month"]
        else:
            info, month = scores[-1]["forecast"], scores[-1]["month"]
        months.setdefault(month, []).append({
            "forecast_id": fid, **info, "official": False,
            "waiting_for_data": not scores, "scores": scores})
    for month, entries in months.items():
        try:
            chosen = official(forecasts, month)
        except OfficialUnknown:
            for entry in entries:
                entry["official"] = None
        else:
            for entry in entries:
                entry["official"] = chosen is not None and entry["forecast_id"] == chosen.forecast_id
        entries.sort(key=lambda e: (e["official"] is not True, str(e["created_at"]),
                                    e["forecast_id"]))
    return {"version": VERSION, "months": dict(sorted(months.items())),
            "unreadable": sorted(unreadable)}


# --- Serving ------------------------------------------------------------------------


def _check_entry(entry: object) -> tuple[date, date]:
    if not isinstance(entry, dict) or set(entry) != set(_ENTRY_KEYS):
        raise ValueError(f"a table entry must have exactly: {', '.join(_ENTRY_KEYS)}")
    if not isinstance(entry["object"], str) or not _TABLE_OBJECT.fullmatch(entry["object"]):
        raise ValueError("a table entry's object must be serving/tables/<id>.json")
    _hex(entry["sha256"], "a table entry's sha256")
    first = _date(entry["first_date"], "first_date")
    last = _date(entry["last_date"], "last_date")
    if first > last:
        raise ValueError("first_date is after last_date")
    return first, last


def check_current(current: object) -> None:
    """Check `serving/current.json`: entries sorted by date, with no date in two."""
    if not isinstance(current, dict) or set(current) != {"tables"}:
        raise ValueError("current.json must have exactly one key, tables")
    if not isinstance(current["tables"], list):
        raise ValueError("tables must be a list")
    ranges = [_check_entry(entry) for entry in current["tables"]]
    for (_, last), (first, _) in zip(ranges, ranges[1:]):
        if first <= last:
            raise ValueError("served tables overlap or aren't sorted by date")


def next_current(current: dict, entry: dict, *, start: date | None) -> dict:
    """`current` with `entry` added. Without `start` (an official table), `entry` must
    not overlap anything. With `start` (a correction), `entry` is served from `start`
    to its last date: a table served across `start` stops the day before it, a table
    served only within those dates is dropped, and tables outside them stay."""
    check_current(current)
    first, last = _check_entry(entry)
    tables = []
    if start is not None:
        if not first <= start <= last:
            raise ValueError("a correction must start within its own dates")
        entry = {**entry, "first_date": start.isoformat()}
        for old in current["tables"]:
            old_first, old_last = _check_entry(old)
            if old_last < start or old_first > last:
                tables.append(old)
            elif old_last > last:
                raise ValueError("a correction can't split a served table in two")
            elif old_first < start:
                tables.append({**old, "last_date": (start - timedelta(days=1)).isoformat()})
    else:
        tables = list(current["tables"])
    tables.append(entry)
    result = {"tables": sorted(tables, key=lambda t: t["first_date"])}
    check_current(result)
    return result


def publish_serving(store: Store, forecast: SavedForecast, *, now: datetime,
                    start: date | None = None) -> dict:
    """Serve a saved month-ahead forecast's table and return the new `current.json`.

    An official table (`start` None) is served for all its dates; a correction only
    from `start`, which must not have begun at `now`. The table is copied byte for
    byte to `serving/tables/<id>.json` (create-only; an identical copy is kept). Then
    `current.json` is written with `if_generation_match` set to the generation read,
    or 0 if absent, so a concurrent writer makes this raise PreconditionFailed. If the
    table is already served, nothing is written. Raises ValueError, writing nothing,
    for a refreshed forecast, a backtest, or a bad table or pointer.
    """
    m = forecast.manifest
    if m["kind"] != "forecast" or m["forecast_type"] != "month_ahead":
        raise ValueError("only month-ahead forecasts are served")
    if (m["corrects"] is None) != (start is None):
        raise ValueError("a correction is served from a start date; an original isn't")
    if start is not None and day_started(start, now):
        raise ValueError(f"{start} has already begun")
    if start is None:
        day_started(date.fromisoformat(m["target_dates"][0]), now)   # checks `now`
    raw = read_file(store, forecast, "table.json")
    obj = f"{TABLES}{forecast.forecast_id}.json"
    found = store.read_bytes(CURRENT)
    current, generation = ({"tables": []}, 0) if found is None else (None, found[1])
    if found is not None:
        try:
            current = json.loads(found[0])
        except ValueError:
            raise ValueError("current.json is not JSON") from None
    check_current(current)
    if any(t["object"] == obj for t in current["tables"]):
        return current
    entry = {"object": obj, "sha256": _sha(raw), "first_date": m["target_dates"][0],
             "last_date": m["target_dates"][-1]}
    result = next_current(current, entry, start=start)
    copy = store.read_bytes(obj)
    if copy is None:
        store.write_bytes(obj, raw, if_generation_match=0)
    elif copy[0] != raw:
        raise ValueError(f"{obj} already holds other bytes")
    store.write_bytes(CURRENT, table_bytes(result), if_generation_match=generation)
    _note(logging.INFO, event="serving_updated", object=obj,
          start=None if start is None else start.isoformat())
    return result


def publish_scorecard(store: Store, scorecard: dict) -> None:
    """Write `serving/scorecard.json` with a generation check (PreconditionFailed if
    another run wrote it in between)."""
    found = store.read_bytes(SCORECARD)
    store.write_bytes(SCORECARD, _json_bytes(scorecard),
                      if_generation_match=0 if found is None else found[1])
