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

**Score** (`save_score` input; `SCORE_KEYS`, all required):

    {"forecast_id": ID, "month": "YYYY-MM",
     "data": {"raw_sha256", "content_sha256", "body_sha256", "last_day_complete"},
     "network_sha256": the forecast's own saved network,
     "scored_at": "YYYY-MM-DDTHH:MM:SSZ",
     "days": every day scored, sorted,
     "live": {"days": [...], "metrics": {...}} or null,
     "backtest": {"days": [...], "metrics": {...}} or null}

`data` is the month's `source.MonthInfo` and the raw upload's sha256. `days` must be
the forecast's target days, less the month's last day while it is open
(`last_day_complete` false). `live` and `backtest` split `days` between them, with no
day in both; a backtest forecast has no `live` row. `metrics` is any JSON object of
finite numbers, never combined across the two rows. The saved score adds `version`,
`status`, `left_out` (target days not scored) and `forecast` (kind, forecast_type,
corrects, reason, created_at, from the manifest).
"""
from __future__ import annotations

import hashlib
import json
import logging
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
    return at >= datetime.combine(day, time(SERVICE_DAY_START_HOUR), tzinfo=PT)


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


def _folder_ids(store: Store) -> dict[str, list[str]]:
    """Each forecast ID in the bucket and the folders it appears in."""
    found: dict[str, set[str]] = {}
    for prefix, depth in (("forecasts/", 4), ("backtests/", 3)):
        for obj in store.list(prefix):
            parts = obj.name.split("/")
            if len(parts) > depth:
                found.setdefault(parts[depth - 1], set()).add("/".join(parts[:depth]) + "/")
    return {fid: sorted(folders) for fid, folders in found.items()}


def _manifest_sha_line(manifest_bytes: bytes) -> bytes:
    return f"{_sha(manifest_bytes)}  {MANIFEST}\n".encode()


def save_forecast(store: Store, forecast: ForecastBundle) -> str:
    """Save a forecast's files, then `manifest.sha256`, then `manifest.json` last, each
    create-only. Returns the ID.

    Raises PreconditionFailed, writing nothing, if the ID is already used anywhere in
    the bucket, even by a partial folder; this is checked right after the manifest,
    before the files. Raises ValueError, writing nothing, if any check fails.
    """
    m = forecast.manifest
    _check_manifest(m)
    fid = m["forecast_id"]
    ids = _folder_ids(store)
    if fid in ids:   # before the file checks: an ID in use is refused whatever the files
        raise PreconditionFailed(f"forecast {fid} already exists in {ids[fid][0]}")
    _check_bundle(forecast)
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
    if MANIFEST not in inside or MANIFEST_SHA not in inside:
        raise _Skip("incomplete")
    expected = set(FORECAST_FILES) | {MANIFEST, MANIFEST_SHA}
    if inside - expected:
        raise _Skip("unexpected_files")
    if inside != expected:
        raise _Skip("incomplete")
    contents = {}
    for name in expected:
        found = store.read_bytes(folder + name)
        if found is None:
            raise _Skip("incomplete")
        contents[name] = found[0]
    if contents[MANIFEST_SHA] != _manifest_sha_line(contents[MANIFEST]):
        raise _Skip("manifest_hash")
    try:
        manifest = json.loads(contents[MANIFEST])
        _check_manifest(manifest)
    except ValueError as e:
        raise _Skip("bad_manifest", str(e)[:200]) from None
    if forecast_folder(manifest) != folder:
        raise _Skip("wrong_folder")
    if any(_sha(contents[name]) != manifest["files"][name] for name in FORECAST_FILES):
        raise _Skip("file_hash")
    try:
        _check_bundle(ForecastBundle(manifest, {n: contents[n] for n in FORECAST_FILES}))
    except ValueError as e:
        raise _Skip("invalid", str(e)[:200]) from None
    return manifest


def load_forecasts(store: Store, saved_at: SavedAt) -> list[SavedForecast]:
    """Every complete, valid saved forecast and backtest, by save time then ID.

    A folder is skipped, and logged as one JSON line, if it has no manifest, any object
    it shouldn't have, a failed hash or check, or an ID that another folder also uses.
    `saved_at` is the latest creation time among the folder's objects.
    """
    folders: dict[str, list[str]] = {}
    for prefix, depth in (("forecasts/", 4), ("backtests/", 3)):
        for obj in store.list(prefix):
            parts = obj.name.split("/")
            folder = "/".join(parts[:depth]) + "/" if len(parts) > depth else obj.name
            folders.setdefault(folder, []).append(obj.name)
    ids: dict[str, list[str]] = {}
    for folder in folders:
        ids.setdefault(folder.rstrip("/").rsplit("/", 1)[-1], []).append(folder)
    found = []
    for folder, names in sorted(folders.items()):
        try:
            if not folder.endswith("/"):
                raise _Skip("unexpected_files")
            if len(ids[folder.rstrip("/").rsplit("/", 1)[-1]]) > 1:
                raise _Skip("duplicate_id")
            manifest = _load_folder(store, folder, names)
        except _Skip as skip:
            fields = {"detail": skip.detail} if skip.detail else {}
            _note(logging.WARNING, event="forecast_skipped", folder=folder,
                  reason=skip.reason, **fields)
            continue
        when = max(saved_at(store, name) for name in names)
        found.append(SavedForecast(manifest["forecast_id"], manifest, when))
    return sorted(found, key=lambda f: (f.saved_at, f.forecast_id))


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
    never replace it."""
    whole = [d.isoformat() for d in month_days(month)]
    candidates = [f for f in forecasts
                  if f.manifest["kind"] == "forecast"
                  and f.manifest["forecast_type"] == "month_ahead"
                  and f.manifest["month"] == month
                  and f.manifest["corrects"] is None
                  and f.manifest["target_dates"] == whole]
    return min(candidates, key=lambda f: (f.saved_at, f.forecast_id), default=None)


# --- Scores -------------------------------------------------------------------------


def _find_manifest(store: Store, fid: str) -> dict:
    """The checked manifest of saved forecast `fid`. Raises ValueError if there isn't
    exactly one complete folder for it."""
    folders = _folder_ids(store).get(fid, [])
    if len(folders) != 1:
        raise ValueError(f"no single saved forecast {fid}")
    folder = folders[0]
    manifest_found = store.read_bytes(folder + MANIFEST)
    sha_found = store.read_bytes(folder + MANIFEST_SHA)
    if manifest_found is None or sha_found is None:
        raise ValueError(f"forecast {fid} is incomplete")
    if sha_found[0] != _manifest_sha_line(manifest_found[0]):
        raise ValueError(f"the manifest of {fid} doesn't match its hash")
    manifest = json.loads(manifest_found[0])
    _check_manifest(manifest)
    if forecast_folder(manifest) != folder:
        raise ValueError(f"forecast {fid} is in the wrong folder")
    return manifest


def _check_row(row: object, name: str) -> list[date]:
    if row is None:
        return []
    if not isinstance(row, dict) or set(row) != {"days", "metrics"}:
        raise ValueError(f"{name} must be null or have exactly days and metrics")
    if not isinstance(row["metrics"], dict):
        raise ValueError(f"{name} metrics must be an object")
    return _days(row["days"], f"{name} days")


def _check_score(score: object, manifest: dict) -> list[date]:
    """Check a score against its forecast's manifest. Returns the target days left out."""
    if not isinstance(score, dict) or set(score) != set(SCORE_KEYS):
        raise ValueError(f"a score must have exactly these keys: {', '.join(SCORE_KEYS)}")
    data = score["data"]
    if not isinstance(data, dict) or set(data) != set(DATA_KEYS):
        raise ValueError(f"data must have exactly these keys: {', '.join(DATA_KEYS)}")
    for key in ("raw_sha256", "content_sha256", "body_sha256"):
        _hex(data[key], key)
    if not isinstance(data["last_day_complete"], bool):
        raise ValueError("last_day_complete must be true or false")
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
    return [d for d in targets if d not in set(days)]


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


def save_score(store: Store, score: dict) -> str | None:
    """Save a score as `scores/<forecast_id>/<content_sha256>.json`, create-only.

    Returns the object name, or None if that data version is already scored. The first
    score is `original`; a later one that only adds the month's open last day (same
    body_sha256) is `completed`; any other new hash is `revised`. Raises ValueError,
    writing nothing, if the score or an earlier score for the forecast fails a check.
    """
    if not isinstance(score, dict) or "forecast_id" not in score or "data" not in score:
        raise ValueError("a score needs forecast_id and data")
    fid = _forecast_id(score["forecast_id"])
    manifest = _find_manifest(store, fid)
    left_out = _check_score(score, manifest)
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
              "forecast": {key: manifest[key] for key in
                           ("kind", "forecast_type", "corrects", "reason", "created_at")}}
    content = _json_bytes(stored)
    store.write_bytes(name, content, if_generation_match=0)
    _note(logging.INFO, event="score_saved", object=name, status=stored["status"])
    return name


def _read_saved_score(raw: bytes, name: str) -> dict:
    try:
        score = json.loads(raw)
    except ValueError:
        raise ValueError("not JSON") from None
    if not isinstance(score, dict) or score.get("status") not in STATUSES:
        raise ValueError("not a saved score")
    data = score.get("data")
    if not isinstance(data, dict) or set(data) != set(DATA_KEYS):
        raise ValueError("not a saved score")
    if name != f"scores/{score.get('forecast_id')}/{data['content_sha256']}.json":
        raise ValueError("a score is filed under the wrong name")
    if not isinstance(score.get("forecast"), dict):
        raise ValueError("not a saved score")
    return score


def build_scorecard(store: Store, *, forecasts: list[SavedForecast] | None = None) -> dict:
    """Every saved score, by target month and forecast.

    `{"version": 1, "months": {month: [entry]}, "unreadable": [object names]}`, where
    an entry is `{"forecast_id", "kind", "forecast_type", "corrects", "reason",
    "created_at", "official", "scores": [saved score]}`. Each score keeps its live and backtest rows
    apart. Nothing is filtered: bad scores stay, and a file that can't be read is
    listed in `unreadable`. `official` is true or false only when `forecasts` (from
    `load_forecasts`) is given, which also puts each month's official forecast first;
    otherwise it is null. Then entries go by creation time and ID, and scores by
    `scored_at` and name.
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
    months: dict[str, list[dict]] = {}
    for fid, named in by_forecast.items():
        scores = [s for _, s in sorted(named, key=lambda ns: (ns[1].get("scored_at", ""), ns[0]))]
        info = scores[-1]["forecast"]
        month = scores[-1].get("month")
        months.setdefault(str(month), []).append({
            "forecast_id": fid, "kind": info.get("kind"),
            "forecast_type": info.get("forecast_type"), "corrects": info.get("corrects"),
            "reason": info.get("reason"), "official": None,
            "created_at": info.get("created_at"), "scores": scores})
    for month, entries in months.items():
        chosen = official(forecasts, month) if forecasts is not None else None
        for entry in entries:
            if forecasts is not None:
                entry["official"] = chosen is not None and entry["forecast_id"] == chosen.forecast_id
        entries.sort(key=lambda e: (not e["official"], str(e["created_at"]), e["forecast_id"]))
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
