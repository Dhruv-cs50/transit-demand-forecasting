"""The monthly crowding job: check the files, score saved forecasts, refit, save, serve.

    python -m crowding.job --bucket URI [--dry-run] [--correct FORECAST_ID --reason TEXT]
        [--check-late] [--config PATH] [--method PATH] [--network PATH] [--workers N]

Exit codes: 0 done, or nothing new; 1 a check failed; 2 bad arguments; 3 another run
holds the lock or won a race (spec section 9; bucket layout in `crowding.archive`).

**Run order** (each step only after the one before it succeeds):

1. **Check the files.** Every upload in `raw/hourly/` is downloaded, checked against
   its recorded sha256 and run through `source.normalise`. For each month, its rows
   come from the newest upload (by creation time) that holds every day of it, by the
   source's own date column; a month no upload holds whole comes from the newest
   upload that holds any of it, so it is never written. `combine_and_write` builds the
   months in a fresh temporary root on every run. A stored file that no longer matches
   its recorded sha256 exits 1 on every run. A file that fails a file check exits 1
   until a valid upload is made after it; from then on it is skipped with an ERROR
   line (`upload_skipped_invalid`), since uploads are never deleted.
2. **Score** every loaded forecast whose month is now written, against actuals read
   from that month's file and reconstructed with the forecast's **own** saved network,
   labels with its own thresholds. The month's open last day is left out until it is
   complete; once it is, the score also names the next month's upload, which holds that
   day's 12-3 AM trips (`next_raw_sha256`, calendar-dated sources only). Live and
   backtest rows are split with `live_days(f, f.saved_at)` only. A forecast that can't
   be scored (`_UNSCORABLE`: its own data or folder fails, ValueError, KeyError or
   SourceError, or its saved network can't carry the actuals, NoPath or
   UnassignedRiders) is logged and skipped; the run goes on, and exits 1. Any other
   error ends the run.
3. **Plan.** `L` is the latest written month. A month-ahead forecast for `L+2` is made
   if `official()` finds none and the month hasn't ended (if its official forecast
   can't be identified, `L+2` is skipped with an ERROR line and the run exits 1 after
   the rest); a refreshed forecast for the
   days of `L+1` that haven't begun, unless one with the same cutoff and inputs is
   saved. `--correct` makes one month-ahead correction of a month's official forecast
   instead, for its days that haven't begun, with the month's own cutoff. The schedule
   rule is checked here, before any fitting: the network's `published_on` must be
   known and before today, and `valid_from`..`valid_to` must cover every target day.
4. **Refit** the shipped method (`crowding_method.json`; the baseline if it shipped)
   once for every target day, from one `History` at the cutoff, which also gives the
   label thresholds.
5. **Check the output:** all 50 stations once on every target day; finite riders that
   aren't negative, for stations and sections; riders kept through the split within
   PRESERVE (relative), and no riders lost or added while assigning them to sections
   beyond `sections.TOLERANCE` (either sign: `abs(unassigned)`); each day's total, for
   the method and the baseline, between 0.5 and 1.5 times the average of the same day
   type (`contract.day_type`) over the last 8 complete weeks, failing closed if those
   weeks have none of that type (0.25 to 1.5 on federal holidays without Sunday
   service, the day after Thanksgiving and December 24 to January 1); every table
   builds. Any failure
   exits 1 before anything is saved. The largest station-day forecast against that
   station's past peak is logged.
6. **Save** every forecast (create-only, manifest last).
7. **Serve**, last: forecasts are loaded again and the scorecard is published if it
   changed. Then corrections are served from their first day, and `official()`'s
   choice for each of `L+1` and `L+2`, each month on its own: a month whose official
   forecast can't be identified (`OfficialUnknown`), or whose served entry isn't its
   official forecast or a correction of it, or for which this run's month-ahead
   forecast isn't the one chosen, is skipped with an ERROR line (`month_not_served`)
   and left as it is in `current.json`; the other month is still served, and the run
   exits 1.

Once step 2 has run, any later failure except a lost race (exit 3) still publishes the
scorecard, so new scores, good or bad, are shown (ruling R70). `current.json` changes
only in step 7, after every forecast is saved, and those are the run's last writes.

**One run at a time:** the job creates `locks/job.json` (create-only) before it starts
and deletes it at the end. If it exists and is younger than LOCK_MAX_AGE (12 hours,
twice the planned task timeout), the run exits 3. An older one was left by a run that
was stopped: the run takes it over only if it is still the generation it read (exit 3
if another run takes it first), logs an ERROR line (`lock_taken_over`), and goes on. A
lock that can't be read, or that was made more than 5 minutes in the future (it would
never age out), exits 1. `--dry-run` takes no lock and writes
nothing. `--check-late` only reads: from the 11th of a month (Pacific), it logs an
ERROR and exits 1 if no upload holds every day of the previous month.

Logs are one JSON object per line on stdout, with `severity`. They never include a
traceback, locals, raw rows, or a library's own error message.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import logging
import math
import os
import re
import sys
import tempfile
import traceback
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from crowding import sections as section_methods
from crowding import stations as station_methods
from crowding import table as table_module
from crowding.archive import (
    GTFS_KEYS,
    PT,
    SCORECARD,
    CURRENT,
    ForecastBundle,
    OfficialUnknown,
    SavedAt,
    SavedForecast,
    build_scorecard,
    check_current,
    day_started,
    forecast_folder,
    gcs_saved_at,
    live_days,
    load_forecasts,
    official,
    publish_scorecard,
    publish_serving,
    read_file,
    save_forecast,
    save_score,
)
from crowding.contract import (
    cutoff_for,
    day_type,
    month_days,
    other_holidays,
    require_confirmed,
)
from crowding.evaluate import label_counts, run_identity, section_errors, station_errors
from crowding.network import Network, NoPath, load_network
from crowding.source import (
    TRIP_COLUMNS,
    History,
    MonthInfo,
    SourceError,
    combine_and_write,
    normalise,
    station_days,
)
from crowding.stations import STATIONS, StationForecast, StationSpec
from crowding.upload import read_uploads
from machine_learning_files.cloud_store import PreconditionFailed, Store, open_store

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_RACE = 0, 1, 2, 3
LOCK = "locks/job.json"
LOCK_MAX_AGE = timedelta(hours=12)   # ruling R68: twice the planned task timeout
LOCK_SKEW = timedelta(minutes=5)     # ruling R77: a lock further ahead can't be read
DEFAULT_CONFIG = Path("configs/crowding.yaml")
DEFAULT_METHOD = Path("configs/crowding_method.json")
DEFAULT_NETWORK = Path("data/crowding/network.json")
DEFAULT_WORKERS = 4            # ruling R58: projected, not measured
TOTAL_WEEKS = 8
TOTAL_RANGE = (0.5, 1.5)
LOW_DAY_FLOOR = 0.25           # ruling R75: the lower bound on days riders often skip
PRESERVE = 1e-6                # riders kept through the split, relative
LATE_DAY = 11                  # from this day of the month, last month's file is late
SETTINGS = ("station_spec", "share_weeks", "share_alpha", "baseline_days")
METHOD_KEYS = ("method", *SETTINGS, "network_sha256")
PARQUETS = ("method_stations", "method_sections", "baseline_stations", "baseline_sections")

# Named, not __name__: under `python -m crowding.job` that is "__main__", outside the
# "crowding" logger that main() sends to stdout.
log = logging.getLogger("crowding.job")

_PACKAGE = Path(__file__).resolve().parent
_ID_STAMP = re.compile(r"/([0-9]{8}T[0-9]{6}Z)-[0-9a-f]{8}/")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_GIT_SHA = re.compile(r"[0-9a-f]{40}")
# Their messages can hold paths, so they are logged by type only.
_TYPE_ONLY = (ImportError, OSError, BrokenProcessPool)
# One forecast's own problems while scoring it: its data or folder, or its saved network
# can't carry the actuals. They skip that forecast only (rulings R73, R78).
_UNSCORABLE = (ValueError, KeyError, SourceError, NoPath, section_methods.UnassignedRiders)


class CheckFailed(RuntimeError):
    """A check failed: exit 1. The message is the job's own and safe to log."""


class Race(RuntimeError):
    """Another run holds the lock or won a race: exit 3."""


@dataclass(frozen=True)
class Inputs:
    """The config, the shipped method and the network, with the hashes recorded."""
    cfg: dict
    cfg_sha256: str
    method: dict
    method_sha256: str
    network: bytes


def load_inputs(config: Path, method: Path, network: Path) -> Inputs:
    cfg_bytes, method_bytes = Path(config).read_bytes(), Path(method).read_bytes()
    try:
        cfg, chosen = yaml.safe_load(cfg_bytes), json.loads(method_bytes)
    except ValueError:
        raise CheckFailed("the config or the method file can't be read") from None
    return Inputs(cfg, _sha(cfg_bytes), chosen, _sha(method_bytes), Path(network).read_bytes())


@dataclass(frozen=True)
class Deps:
    """What the job takes from outside, so tests can replace it."""
    now: Callable[[], datetime]
    saved_at: SavedAt
    code_commit: str
    # (history, days, spec, cfg, workers) -> StationForecast
    fit: Callable[..., StationForecast] = station_methods.forecast_stations
    workers: int = DEFAULT_WORKERS


# --- Small helpers -------------------------------------------------------------------


def _note(level: int, **fields) -> None:
    """One JSON object per line. Callers never pass file contents."""
    log.log(level, json.dumps(fields, sort_keys=True, default=str))


def _safe(error: BaseException) -> str:
    """The error's type, and its message only if the job or crowding's own code raised
    it. A library's message can quote raw rows or paths."""
    name = type(error).__name__
    if isinstance(error, (CheckFailed, Race)):
        return str(error)
    if isinstance(error, _TYPE_ONLY):
        return f"{name} (message not shown)"
    frames = traceback.extract_tb(error.__traceback__)
    inside = bool(frames) and Path(frames[-1].filename).resolve().is_relative_to(_PACKAGE)
    return f"{name}: {error}" if inside else f"{name} (raised by a library; message not shown)"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _iso(days) -> list[str]:
    return [d.isoformat() for d in days]


def _add_months(month: str, n: int) -> str:
    return str(pd.Period(month, freq="M") + n)


def _today(now: datetime) -> date:
    return now.astimezone(PT).date()


def _on(frame: pd.DataFrame, days) -> pd.DataFrame:
    """Only the rows on `days`."""
    keep = pd.DatetimeIndex(frame["service_date"]).isin(pd.DatetimeIndex(list(days)).as_unit("us"))
    return frame[keep].reset_index(drop=True)


def _parquet(frame: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    frame.to_parquet(buffer, index=False)
    return buffer.getvalue()


def _network(content: bytes, work: Path) -> Network:
    path = work / f"network-{_sha(content)[:16]}.json"
    path.write_bytes(content)
    return load_network(path)


class _ReadOnly:
    """A store for dry runs: any write is a bug, so it raises."""

    def __init__(self, inner: Store) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def upload(self, *args, **kwargs):
        raise RuntimeError("a dry run writes nothing")

    write_bytes = delete = upload


@contextlib.contextmanager
def _lock(store: Store, now: datetime) -> Iterator[None]:
    body = (json.dumps({"created_at": now.astimezone(timezone.utc).strftime(_STAMP)})
            + "\n").encode()
    try:
        info = store.write_bytes(LOCK, body, if_generation_match=0)
    except PreconditionFailed:
        info = _take_over(store, body, now)
    try:
        yield
    finally:
        try:
            store.delete(LOCK, if_generation_match=info.generation)
        except Exception as e:   # never hide the run's own result
            _note(logging.ERROR, event="lock_not_released", object=LOCK, error=_safe(e))


def _take_over(store: Store, body: bytes, now: datetime):
    """Take over a lock older than LOCK_MAX_AGE, left by a run that was killed (ruling
    R68), only if it is still the generation read. Raises Race if another run holds it
    or takes it over first."""
    found = store.read_bytes(LOCK)
    if found is None:
        raise Race(f"another run held {LOCK} a moment ago")
    content, generation = found
    try:
        created = datetime.strptime(json.loads(content)["created_at"], _STAMP).replace(
            tzinfo=timezone.utc)
    except (ValueError, KeyError, TypeError):
        raise CheckFailed(f"{LOCK} can't be read; if no run is going, delete it by "
                          "hand") from None
    if created > now + LOCK_SKEW:     # it would never age out (ruling R77)
        raise CheckFailed(f"{LOCK} can't be read: it was made in the future, at "
                          f"{created:%Y-%m-%dT%H:%M:%SZ}; if no run is going, delete it "
                          "by hand")
    age = now - created
    if age < LOCK_MAX_AGE:
        raise Race(f"another run holds {LOCK}, made at {created:%Y-%m-%dT%H:%M:%SZ}")
    try:
        info = store.write_bytes(LOCK, body, if_generation_match=generation)
    except PreconditionFailed:
        raise Race(f"another run took over the old {LOCK} first") from None
    _note(logging.ERROR, event="lock_taken_over", object=LOCK,
          created_at=created.strftime(_STAMP), age_hours=round(age / timedelta(hours=1), 2),
          message="a run that was stopped left its lock behind")
    return info


# --- 1. The files --------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class _Upload:
    object: str
    sha256: str
    created: datetime
    rows: Path                  # its normalised trips, as parquet
    dates: frozenset[date]      # the source's own dates


@dataclass(frozen=True, eq=False)
class _Data:
    root: Path | None
    months: dict[str, MonthInfo]      # every month written
    raw: dict[str, str]               # month -> sha256 of the upload it came from
    chosen: dict[str, str] = field(default_factory=dict)   # the same, for every month
                                                           # any upload holds


def _source_column(cfg: dict) -> str:
    meaning = cfg["source_contract"]["date_meaning"]
    return "calendar_date" if meaning == "calendar" else "service_date"


def _check_uploads(store: Store, cfg: dict, saved_at: SavedAt, today: date,
                   work: Path) -> list[_Upload]:
    """Download, hash-check and normalise every upload. Raises CheckFailed.

    A stored file that no longer matches its recorded sha256 always fails. One that
    fails a file check blocks the run only until a valid upload is made after it; from
    then on it is skipped with an ERROR line (ruling R72)."""
    column = _source_column(cfg)
    found, invalid = [], []
    for i, record in enumerate(sorted(read_uploads(store), key=lambda r: r["object"])):
        local = work / "raw" / str(i) / record["filename"]
        store.download(record["object"], local)
        if _file_sha(local) != record["sha256"]:
            raise CheckFailed(f"{record['object']} doesn't match its recorded sha256")
        created = saved_at(store, record["object"])
        try:
            trips = normalise(local, cfg, today)
        except SourceError as e:
            invalid.append((record["object"], created, str(e)))
            local.unlink()
            continue
        local.unlink()
        dates = frozenset(pd.DatetimeIndex(trips[column].unique()).date)
        rows = work / "rows" / f"{i}.parquet"
        rows.parent.mkdir(parents=True, exist_ok=True)
        trips.to_parquet(rows, index=False)
        del trips
        found.append(_Upload(record["object"], record["sha256"], created, rows, dates))
        _note(logging.INFO, event="file_checked", object=record["object"], days=len(dates))
    for name, created, message in invalid:
        if not any(u.created > created for u in found):
            raise CheckFailed(f"{name} failed a file check: {message}")
        _note(logging.ERROR, event="upload_skipped_invalid", object=name, error=message,
              message="a valid upload was made after it, so it is skipped")
    return found


def _choose(uploads: list[_Upload]) -> dict[str, _Upload]:
    """Each month's upload: the newest that holds every day of it, else the newest that
    holds any (so the month is never written from two files)."""
    newest_first = sorted(uploads, key=lambda u: (u.created, u.object), reverse=True)
    chosen = {}
    for month in sorted({f"{d:%Y-%m}" for u in uploads for d in u.dates}):
        days = set(month_days(month))
        whole = [u for u in newest_first if days <= u.dates]
        chosen[month] = (whole or [u for u in newest_first if days & u.dates])[0]
    return chosen


def _frames(uploads: list[_Upload], chosen: dict[str, _Upload],
            column: str) -> Iterator[pd.DataFrame]:
    """Each upload's rows for the months it was chosen for, by the source's own dates,
    one table at a time."""
    for upload in uploads:
        months = sorted(m for m, u in chosen.items() if u is upload)
        if not months:
            continue
        trips = pd.read_parquet(upload.rows)
        keep = np.isin(trips[column].to_numpy().astype("datetime64[M]"),
                       np.array(months, dtype="datetime64[M]"))
        part = trips[keep].reset_index(drop=True)
        del trips
        yield part
        del part


def _assemble(uploads: list[_Upload], cfg: dict, work: Path) -> _Data:
    chosen = _choose(uploads)
    if not chosen:
        return _Data(None, {}, {}, {})
    root = work / "data"     # fresh on every run
    written = combine_and_write(_frames(uploads, chosen, _source_column(cfg)), root,
                                date_meaning=cfg["source_contract"]["date_meaning"])
    return _Data(root, written, {m: chosen[m].sha256 for m in written},
                 {m: u.sha256 for m, u in chosen.items()})


# --- 2. Scores -------------------------------------------------------------------------


def _rates(frame: pd.DataFrame) -> dict:
    """Totals, and WAPE and bias in percent when there are actual riders. A rate that
    isn't defined is left out (saved scores hold no null)."""
    totals = {key: math.fsum(frame[key].to_numpy(dtype="float64"))
              for key in ("abs_err", "actual", "forecast")}
    if totals["actual"] > 0:
        totals["wape"] = 100.0 * totals["abs_err"] / totals["actual"]
        totals["bias"] = 100.0 * (totals["forecast"] - totals["actual"]) / totals["actual"]
    return totals


def _labels(counts: dict) -> dict:
    out = {"matched": counts["matched"], "cells": counts["cells"]}
    if counts["cells"]:
        out["share"] = counts["matched"] / counts["cells"]
    return out


def _metrics(days: list[date], frames: dict[str, pd.DataFrame], actual: dict,
             network: Network, cfg: dict, cuts: dict) -> dict:
    out = {}
    for which in ("method", "baseline"):
        stations = station_errors(_on(frames[f"{which}_stations"], days),
                                  _on(actual["stations"], days))
        cells = section_errors(_on(frames[f"{which}_sections"], days),
                               _on(actual["sections"], days), network, cfg)
        out[which] = {"station_day": _rates(stations), "section": _rates(cells),
                      "labels": _labels(label_counts(cells, cuts))}
    return out


def _actual_trips(root: Path, month: str, days: list[date]) -> pd.DataFrame:
    """The month's trips on `days`, from its own file. Only actuals are read this way;
    forecasts read ridership through `History` alone."""
    trips = pd.read_parquet(root / "trips" / f"{month}.parquet", columns=TRIP_COLUMNS)
    return _on(trips, days)


def _score(store: Store, f: SavedForecast, data: _Data, info: MonthInfo, cfg: dict,
           now: datetime, work: Path) -> dict | None:
    """The score of `f` against its month's actuals, or None if no day can be scored yet."""
    m = f.manifest
    month = m["month"]
    last = month_days(month)[-1]
    days = [d for d in (date.fromisoformat(x) for x in m["target_dates"])
            if info.last_day_complete or d != last]
    if not days:
        return None
    network = _network(read_file(store, f, "network.json"), work)
    cuts = json.loads(read_file(store, f, "thresholds.json"))
    frames = {name: pd.read_parquet(io.BytesIO(read_file(store, f, f"{name}.parquet")))
              for name in PARQUETS}
    trips = _actual_trips(data.root, month, days)
    actual = {"stations": station_days(trips, days),
              "sections": section_methods.reconstruct(trips, network, cfg).sections}
    del trips
    scored = set(days)
    live = [d for d in live_days(f, f.saved_at) if d in scored]
    backtest = [d for d in days if d not in set(live)]

    def row(subset: list[date]) -> dict | None:
        if not subset:
            return None
        return {"days": _iso(subset),
                "metrics": _metrics(subset, frames, actual, network, cfg, cuts)}

    provenance = {"raw_sha256": data.raw[month], "content_sha256": info.content_sha256,
                  "body_sha256": info.body_sha256,
                  "last_day_complete": info.last_day_complete}
    following = _add_months(month, 1)
    # With calendar dates, the last day's 12-3 AM trips come from the next month's
    # upload (ruling R74). Service dates keep them in the month's own file.
    if (info.last_day_complete and _source_column(cfg) == "calendar_date"
            and following in data.chosen):
        provenance["next_raw_sha256"] = data.chosen[following]
    return {"forecast_id": f.forecast_id, "month": month, "data": provenance,
            "network_sha256": m["network_sha256"],
            "scored_at": now.astimezone(timezone.utc).strftime(_STAMP),
            "days": _iso(days), "live": row(live), "backtest": row(backtest)}


def _score_all(store: Store, loaded: list[SavedForecast], data: _Data, cfg: dict,
               now: datetime, work: Path, dry_run: bool) -> int:
    """Score every forecast whose month is written. Returns how many failed: a
    forecast that can't be scored (`_UNSCORABLE`: its own data or folder, or a saved
    network that can't carry the actuals) is logged and skipped; anything else, such as
    MemoryError or a store error, ends the run."""
    failed = 0
    for f in loaded:
        info = data.months.get(f.manifest["month"])
        if info is None:
            continue
        name = f"scores/{f.forecast_id}/{info.content_sha256}.json"
        if store.read_bytes(name) is not None:
            continue
        try:
            score = _score(store, f, data, info, cfg, now, work)
            if score is None:
                continue
            if dry_run:
                _note(logging.INFO, event="score_ready", forecast_id=f.forecast_id,
                      days=len(score["days"]))
            else:
                save_score(store, f, score)
        except PreconditionFailed:
            raise Race(f"another run saved {name} first") from None
        except _UNSCORABLE as e:     # this forecast only
            failed += 1
            _note(logging.ERROR, event="score_failed", forecast_id=f.forecast_id,
                  error=_safe(e))
    return failed


# --- 3. The plan ---------------------------------------------------------------------


@dataclass(frozen=True)
class _Target:
    forecast_type: str
    month: str
    days: tuple[date, ...]
    corrects: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class _Plan:
    cutoff: date
    targets: tuple[_Target, ...]
    serve: tuple[str, ...]          # months whose official forecast is served
    input_hashes: dict = field(default_factory=dict)
    unknown: tuple[str, ...] = ()   # months whose official forecast can't be identified


def _input_hashes(inputs: Inputs, data: _Data, cutoff: date) -> dict:
    last = f"{cutoff:%Y-%m}"
    return {"config_sha256": inputs.cfg_sha256, "method_sha256": inputs.method_sha256,
            "months": {m: {"raw_sha256": data.raw[m], "content_sha256": i.content_sha256,
                           "body_sha256": i.body_sha256}
                       for m, i in sorted(data.months.items()) if m <= last}}


def _plan(loaded: list[SavedForecast], data: _Data, inputs: Inputs, now: datetime,
          correct: str | None, reason: str | None) -> _Plan:
    if correct is not None:
        return _plan_correction(loaded, data, inputs, now, correct, reason)
    latest = max(data.months)
    cutoff = month_days(latest)[-1]
    hashes = _input_hashes(inputs, data, cutoff)
    ahead, refresh = _add_months(latest, 2), _add_months(latest, 1)
    targets, unknown = [], []
    ended = day_started(month_days(ahead)[-1] + timedelta(days=1), now)
    if not ended:
        try:
            chosen = official(loaded, ahead)
        except OfficialUnknown as e:     # skip this month only (ruling R69)
            unknown.append(ahead)
            _note(logging.ERROR, event="official_unknown", month=ahead, error=_safe(e))
        else:
            if chosen is None:
                targets.append(_Target("month_ahead", ahead, tuple(month_days(ahead))))
    remaining = tuple(d for d in month_days(refresh) if not day_started(d, now))
    done = any(f.manifest["kind"] == "forecast" and f.manifest["forecast_type"] == "refreshed"
               and f.manifest["month"] == refresh and f.manifest["cutoff"] == cutoff.isoformat()
               and f.manifest["input_hashes"] == hashes for f in loaded)
    if remaining and not done:
        targets.append(_Target("refreshed", refresh, remaining))
    return _Plan(cutoff, tuple(targets), (refresh, ahead), hashes, tuple(unknown))


def _plan_correction(loaded, data, inputs, now, correct, reason) -> _Plan:
    target = next((f for f in loaded if f.forecast_id == correct), None)
    if target is None:
        raise CheckFailed(f"no saved forecast {correct} loads")
    month = target.manifest["month"]
    chosen = official(loaded, month)
    if chosen is None or chosen.forecast_id != correct:
        raise CheckFailed(f"only a month's official month-ahead forecast can be corrected; "
                          f"{correct} isn't {month}'s")
    cutoff = cutoff_for(month)
    if f"{cutoff:%Y-%m}" not in data.months:
        raise CheckFailed(f"{month}'s cutoff month, {cutoff:%Y-%m}, isn't in the files")
    remaining = tuple(d for d in month_days(month) if not day_started(d, now))
    if not remaining:
        raise CheckFailed(f"every day of {month} has begun, so riders can't see a correction")
    hashes = _input_hashes(inputs, data, cutoff)
    return _Plan(cutoff, (_Target("month_ahead", month, remaining, correct, reason),), (),
                 hashes)


def _check_schedule(net: dict, targets: tuple[_Target, ...], now: datetime) -> None:
    """A live forecast may use only a schedule published before it is made, covering
    every target day. The spec doesn't say what to do otherwise, so stop and ask."""
    ask = "; ask the user before saving a live forecast with it"
    if net["published_on"] is None:
        raise CheckFailed(f"the network's publication date is unknown{ask}")
    if date.fromisoformat(net["published_on"]) >= _today(now):
        raise CheckFailed(f"the network was published on {net['published_on']}, not before "
                          f"today{ask}")
    first, last = date.fromisoformat(net["valid_from"]), date.fromisoformat(net["valid_to"])
    for t in targets:
        if t.days[0] < first or t.days[-1] > last:
            raise CheckFailed(f"the network is valid {first} to {last}, which doesn't cover "
                              f"{t.days[0]} to {t.days[-1]}{ask}")


def check_history_start(history, cfg: dict) -> None:
    start = date.fromisoformat(str(cfg["history_start"]))
    if history.first_day < start:
        raise CheckFailed(f"the data starts on {history.first_day}, before history_start, "
                          f"{start}")


# --- 4 and 5. Refit and check --------------------------------------------------------


def _check_rows(rows: pd.DataFrame, days: tuple[date, ...], recent: dict[str, float],
                cfg: dict, what: str) -> None:
    """All 50 stations once on every day, finite riders that aren't negative, and each
    day's total within TOTAL_RANGE of the recent weeks' average for its own day type
    (ruling R71). A day type the recent weeks don't have fails closed."""
    stamps = pd.DatetimeIndex(rows["service_date"])
    expected = pd.MultiIndex.from_product([pd.DatetimeIndex(list(days)), STATIONS])
    found = pd.MultiIndex.from_arrays([stamps.as_unit("ns"), pd.Index(rows["station"]).astype(str)])
    if len(found) != len(expected) or found.has_duplicates or not found.sort_values().equals(
            expected.sort_values()):
        raise CheckFailed(f"{what}: the forecast must have all {len(STATIONS)} stations once "
                          "on every target day")
    riders = rows["riders"].to_numpy(dtype="float64", na_value=np.nan)
    if not (np.isfinite(riders) & (riders >= 0)).all():
        raise CheckFailed(f"{what}: station riders must be finite and not negative")
    totals = pd.Series(riders).groupby(stamps.date).sum()
    low_days = _low_days(days, cfg)
    for day in days:
        kind = day_type(day, cfg)
        if kind not in recent:
            raise CheckFailed(f"{what}: the last {TOTAL_WEEKS} complete weeks have no "
                              f"{kind} days to check {day} against")
        ratio = float(totals[day]) / recent[kind]
        low, high = (LOW_DAY_FLOOR if day in low_days else TOTAL_RANGE[0]), TOTAL_RANGE[1]
        if not low <= ratio <= high:
            raise CheckFailed(f"{what}: {day} ({kind}) totals {ratio:.3f} times the average "
                              f"{kind} of the last {TOTAL_WEEKS} complete weeks, outside "
                              f"{low} to {high}")


def _low_days(days, cfg: dict) -> set[date]:
    """Days whose total may fall to LOW_DAY_FLOOR of their day type (ruling R75): federal
    holidays without Sunday service (`contract.other_holidays`, the dates
    `is_other_holiday` uses), the day after Thanksgiving, and December 24 to January 1."""
    first, last = min(days), max(days)
    low = set(other_holidays(first, last, cfg))
    for year in range(first.year, last.year + 1):
        november_22 = date(year, 11, 22)        # the fourth Thursday is the 22nd-28th
        thanksgiving = november_22 + timedelta(days=(3 - november_22.weekday()) % 7)
        low.add(thanksgiving + timedelta(days=1))
        low.update(date(year, 12, d) for d in range(24, 32))
        low.add(date(year, 1, 1))
    return low


def _check_sections(frame: pd.DataFrame, what: str) -> None:
    riders = frame["riders"].to_numpy(dtype="float64", na_value=np.nan)
    if not (np.isfinite(riders) & (riders >= 0)).all():
        raise CheckFailed(f"{what}: section riders must be finite and not negative")


def _recent_totals(history: History, cfg: dict) -> dict[str, float]:
    """The average daily total of each day type over the last TOTAL_WEEKS complete
    weeks. A day type with no riders there is left out, so its days fail closed."""
    days = history.complete_weeks(TOTAL_WEEKS)
    rows = _on(history.station_days(), days)
    by_day = rows.groupby(pd.DatetimeIndex(rows["service_date"]).date)["riders"].sum()
    totals = {}
    for kind in sorted({day_type(d, cfg) for d in days}):
        same = [d for d in days if day_type(d, cfg) == kind]
        mean = math.fsum(float(by_day.get(d, 0.0)) for d in same) / len(same)
        if mean > 0:
            totals[kind] = mean
    return totals


def _report_largest(t: _Target, rows: pd.DataFrame, peaks: pd.Series) -> None:
    """Log the station-day forecast that is largest against its station's past peak."""
    peak = rows["station"].map(peaks).to_numpy(dtype="float64", na_value=0.0)
    riders = rows["riders"].to_numpy(dtype="float64")
    known = peak > 0
    unseen = sorted(set(rows["station"][~known & (riders > 0)]))
    if unseen:
        _note(logging.WARNING, event="forecast_without_past_riders",
              forecast_type=t.forecast_type, month=t.month, stations=unseen)
    if not known.any():
        return
    ratio = np.full(len(rows), -np.inf)
    ratio[known] = riders[known] / peak[known]
    i = int(np.argmax(ratio))
    _note(logging.INFO, event="largest_forecast", forecast_type=t.forecast_type,
          month=t.month, station=str(rows["station"].iloc[i]),
          service_date=pd.Timestamp(rows["service_date"].iloc[i]).date().isoformat(),
          forecast=float(riders[i]), past_max=float(peak[i]), ratio=float(ratio[i]))


def _created_at(store: Store, now: datetime) -> str:
    """Now, or one second after the latest ID already in the bucket, so a retry never
    reuses a partial save's ID."""
    stamp = now.astimezone(timezone.utc).replace(microsecond=0)
    for prefix in ("forecasts/", "backtests/"):
        for obj in store.list(prefix):
            match = _ID_STAMP.search(obj.name)
            if match:
                used = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(
                    tzinfo=timezone.utc)
                stamp = max(stamp, used + timedelta(seconds=1))
    return stamp.strftime(_STAMP)


def _build(history: History, plan: _Plan, inputs: Inputs, network: Network, deps: Deps,
           created: str) -> list[ForecastBundle]:
    """Fit once for every target day, then check and package each target. Raises
    CheckFailed before anything is saved."""
    cfg, method = inputs.cfg, inputs.method
    net = json.loads(inputs.network)
    days = sorted({d for t in plan.targets for d in t.days})
    n = method["baseline_days"]
    base_rows = station_methods.baseline_stations(history, days, n, cfg)
    base_sections = section_methods.baseline_sections(history, days, n, network, cfg)
    stations_method = method["method"] == "stations"
    if stations_method:
        spec = StationSpec(method["station_spec"]["kind"], method["station_spec"]["params"])
        method_rows = deps.fit(history, days, spec, cfg, deps.workers).rows
        shares = section_methods.shares(history, method["share_weeks"],
                                        method["share_alpha"], cfg)
    else:                      # the baseline shipped, so it is the method
        method_rows = base_rows
    # The thresholds come from the same History as the forecast.
    cuts = table_module.thresholds(history, network, cfg)
    recent = _recent_totals(history, cfg)
    peaks = history.station_days().groupby("station")["riders"].max()
    bundles = []
    for t in plan.targets:
        what = f"{t.forecast_type} {t.month}"
        rows, b_rows = _on(method_rows, t.days), _on(base_rows, t.days)
        b_sections = _on(base_sections, t.days)
        _check_rows(rows, t.days, recent, cfg, f"{what} ({method['method']})")
        _check_rows(b_rows, t.days, recent, cfg, f"{what} (baseline)")
        if stations_method:
            trips = section_methods.split(rows, shares, cfg)
            total = math.fsum(rows["riders"].to_numpy(dtype="float64"))
            kept = math.fsum(trips["riders"].to_numpy(dtype="float64"))
            if not abs(kept - total) <= PRESERVE * max(1.0, total):
                raise CheckFailed(f"{what}: the split kept {kept} of {total} riders")
            result = section_methods.reconstruct(trips, network, cfg)
            # Any riders lost or added beyond rounding, of either sign, fail the run.
            if not abs(result.unassigned) <= section_methods.TOLERANCE * max(1.0, total):
                raise CheckFailed(f"{what}: riders were lost or added while assigning them "
                                  "to sections")
            sections = result.sections
            del trips
        else:
            sections = b_sections
        _check_sections(sections, f"{what} ({method['method']})")
        _check_sections(b_sections, f"{what} (baseline)")
        _report_largest(t, rows, peaks)
        meta = {"forecast_type": t.forecast_type, "method": method["method"],
                "data_through": plan.cutoff.isoformat(), "created_at": created,
                "day_types": {d.isoformat(): day_type(d, cfg) for d in t.days}}
        try:
            table = table_module.build_table(sections, cuts, network, meta)
        except ValueError as e:
            raise CheckFailed(f"{what}: the table can't be built: {e}") from None
        files = {"method_stations.parquet": _parquet(rows),
                 "method_sections.parquet": _parquet(sections),
                 "baseline_stations.parquet": _parquet(b_rows),
                 "baseline_sections.parquet": _parquet(b_sections),
                 "thresholds.json": (json.dumps(cuts, sort_keys=True, allow_nan=False)
                                     + "\n").encode(),
                 "table.json": table_module.table_bytes(table),
                 "network.json": inputs.network}
        manifest = {
            "version": 1, "forecast_id": table["forecast_id"], "kind": "forecast",
            "forecast_type": t.forecast_type, "month": t.month,
            "cutoff": plan.cutoff.isoformat(), "created_at": created,
            "target_dates": _iso(t.days), "method": method["method"],
            "method_settings": {key: method[key] for key in SETTINGS},
            "code_commit": deps.code_commit, "input_hashes": plan.input_hashes,
            "gtfs": {key: net[key] for key in GTFS_KEYS},
            "network_sha256": network.sha256,
            "files": {name: _sha(content) for name, content in files.items()},
            "corrects": t.corrects, "reason": t.reason}
        bundles.append(ForecastBundle(manifest, files))
    return bundles


# --- 6 and 7. Save and serve -----------------------------------------------------------


def _save(store: Store, bundles: list[ForecastBundle]) -> None:
    for bundle in bundles:
        fid = bundle.manifest["forecast_id"]
        try:
            save_forecast(store, bundle)
        except PreconditionFailed:
            found = store.read_bytes(forecast_folder(bundle.manifest) + "manifest.json")
            if found is not None and json.loads(found[0]) == bundle.manifest:
                raise Race(f"another run saved forecast {fid} first") from None
            raise CheckFailed(f"forecast ID {fid} is already used; run the job again") from None


def _current(store: Store) -> dict:
    found = store.read_bytes(CURRENT)
    if found is None:
        return {"tables": []}
    try:
        current = json.loads(found[0])
        check_current(current)
    except ValueError:
        raise CheckFailed(f"{CURRENT} can't be read") from None
    return current


def _serve_official(store: Store, loaded: list[SavedForecast], month: str,
                    ours: str | None, now: datetime) -> None:
    chosen = official(loaded, month)
    if ours is not None and (chosen is None or chosen.forecast_id != ours):
        raise CheckFailed(f"this run's forecast {ours} isn't {month}'s official one, "
                          f"{chosen.forecast_id if chosen else 'none'}: another run saved first")
    if chosen is None:
        return
    entries = [t for t in _current(store)["tables"] if t["first_date"][:7] == month]
    if not entries:
        try:
            publish_serving(store, chosen, now=now)
        except ValueError as e:
            raise CheckFailed(f"{month} can't be served: {e}") from None
        return
    allowed = {chosen.forecast_id} | {f.forecast_id for f in loaded
                                      if f.manifest["corrects"] == chosen.forecast_id}
    for entry in entries:
        served = entry["object"].rsplit("/", 1)[-1].removesuffix(".json")
        if served not in allowed:
            raise CheckFailed(f"{CURRENT} serves {served} for {month}, not its official "
                              f"forecast {chosen.forecast_id} or a correction of it")


def _publish_scorecard(store: Store, loaded: list[SavedForecast]) -> None:
    card = build_scorecard(store, forecasts=loaded)
    found = store.read_bytes(SCORECARD)
    if found is not None:
        try:
            if json.loads(found[0]) == card:
                return
        except ValueError:
            pass
    publish_scorecard(store, card)
    _note(logging.INFO, event="scorecard_updated")


def _serve(store: Store, plan: _Plan, bundles: list[ForecastBundle], deps: Deps) -> list[str]:
    """Publish the scorecard, then serve: corrections, then each month on its own
    (ruling R69). Returns the months that couldn't be served, each logged at ERROR;
    `current.json` is left alone for them. The serving writes come last."""
    loaded = load_forecasts(store, deps.saved_at)
    now = deps.now()
    _publish_scorecard(store, loaded)
    for bundle in bundles:
        m = bundle.manifest
        if m["corrects"] is not None:
            fid = m["forecast_id"]
            saved = next((f for f in loaded if f.forecast_id == fid), None)
            chosen = official(loaded, m["month"])
            if saved is None or chosen is None or chosen.forecast_id != m["corrects"]:
                raise CheckFailed(f"correction {fid} can't be served")
            try:
                publish_serving(store, saved, now=now,
                                start=date.fromisoformat(m["target_dates"][0]))
            except ValueError as e:
                raise CheckFailed(f"correction {fid} can't be served: {e}") from None
    ours = {b.manifest["month"]: b.manifest["forecast_id"] for b in bundles
            if b.manifest["forecast_type"] == "month_ahead" and b.manifest["corrects"] is None}
    skipped = []
    for month in plan.serve:
        try:
            _serve_official(store, loaded, month, ours.get(month), now)
        except (OfficialUnknown, CheckFailed) as e:
            skipped.append(month)
            _note(logging.ERROR, event="month_not_served", month=month, error=_safe(e))
    return skipped


# --- The run ---------------------------------------------------------------------------


def _check_inputs(inputs: Inputs) -> None:
    require_confirmed(inputs.cfg)
    method = inputs.method
    if not isinstance(method, dict) or any(key not in method for key in METHOD_KEYS):
        raise CheckFailed(f"the method file needs {', '.join(METHOD_KEYS)}")
    if method["method"] not in table_module.METHODS:
        raise CheckFailed(f"unknown method {method['method']!r}")
    if method["network_sha256"] != _sha(inputs.network):
        raise CheckFailed("the network isn't the one the method was chosen with "
                          "(crowding_method.json's network_sha256)")


def _run(store: Store, inputs: Inputs, deps: Deps, now: datetime, work: Path, *,
         dry_run: bool, correct: str | None, reason: str | None) -> int:
    cfg = inputs.cfg
    uploads = _check_uploads(store, cfg, deps.saved_at, _today(now), work)
    data = _assemble(uploads, cfg, work)
    _note(logging.INFO, event="files_checked", uploads=len(uploads), months=sorted(data.months))
    loaded = load_forecasts(store, deps.saved_at)
    failed = _score_all(store, loaded, data, cfg, now, work, dry_run)
    if not data.months:
        _note(logging.INFO, event="nothing_to_do", reason="no complete month in the files")
        return EXIT_FAILED if failed else EXIT_OK
    try:
        return _after_scoring(store, inputs, deps, now, work, data, loaded, failed,
                              dry_run=dry_run, correct=correct, reason=reason)
    except (Race, PreconditionFailed):
        raise
    except Exception as e:
        # Ruling R70: once scoring has run, its scores are published even if a later
        # step fails (except a lost race). current.json is left alone.
        if not dry_run:
            try:
                _publish_scorecard(store, load_forecasts(store, deps.saved_at))
            except Exception as card_error:      # the run's own error is the one to report
                _note(logging.ERROR, event="scorecard_not_published",
                      error=_safe(card_error))
        if isinstance(e, OfficialUnknown):
            raise CheckFailed(str(e)) from None
        raise


def _after_scoring(store: Store, inputs: Inputs, deps: Deps, now: datetime, work: Path,
                   data: _Data, loaded: list[SavedForecast], failed: int, *, dry_run: bool,
                   correct: str | None, reason: str | None) -> int:
    """Steps 3 to 7."""
    cfg = inputs.cfg
    plan = _plan(loaded, data, inputs, now, correct, reason)
    bundles: list[ForecastBundle] = []
    if plan.targets:
        _check_schedule(json.loads(inputs.network), plan.targets, now)
        network = _network(inputs.network, work)
        history = History.until(data.root, plan.cutoff)
        check_history_start(history, cfg)
        bundles = _build(history, plan, inputs, network, deps, _created_at(store, now))
        del history
    for bundle in bundles:
        m = bundle.manifest
        _note(logging.INFO, event="forecast_ready", forecast_id=m["forecast_id"],
              forecast_type=m["forecast_type"], month=m["month"], cutoff=m["cutoff"],
              days=len(m["target_dates"]), corrects=m["corrects"])
    if dry_run:
        return EXIT_FAILED if failed or plan.unknown else EXIT_OK
    _save(store, bundles)
    skipped = _serve(store, plan, bundles, deps)
    _note(logging.INFO, event="job_done", saved=[b.manifest["forecast_id"] for b in bundles],
          scores_failed=failed, months_not_served=skipped)
    return EXIT_FAILED if failed or plan.unknown or skipped else EXIT_OK


def run(store: Store, inputs: Inputs, deps: Deps, *, dry_run: bool = False,
        correct: str | None = None, reason: str | None = None) -> int:
    """One monthly run (see the module docstring). Returns the exit code."""
    try:
        if (correct is None) != (reason is None) or (reason is not None and not reason.strip()):
            raise CheckFailed("--correct and --reason go together, with a reason")
        now = deps.now()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise CheckFailed("the clock must give a time with a time zone")
        _check_inputs(inputs)
        with tempfile.TemporaryDirectory(prefix="crowding-job-") as tmp:
            if dry_run:
                return _run(_ReadOnly(store), inputs, deps, now, Path(tmp), dry_run=True,
                            correct=correct, reason=reason)
            with _lock(store, now):
                return _run(store, inputs, deps, now, Path(tmp), dry_run=False,
                            correct=correct, reason=reason)
    except (Race, PreconditionFailed) as e:
        _note(logging.ERROR, event="job_failed", exit_code=EXIT_RACE,
              error=_safe(e) if isinstance(e, Race) else "another run won a race "
              "(PreconditionFailed)")
        return EXIT_RACE
    except Exception as e:     # no traceback: it can show library messages
        _note(logging.ERROR, event="job_failed", exit_code=EXIT_FAILED, error=_safe(e))
        return EXIT_FAILED


def check_late(store: Store, *, cfg: dict, deps: Deps) -> int:
    """From the 11th (Pacific), exit 1 with an ERROR if no upload holds every day of the
    previous month. Reads only; sends nothing."""
    try:
        now = deps.now()
        today = _today(now)
        previous = _add_months(f"{today:%Y-%m}", -1)
        if today.day < LATE_DAY:
            _note(logging.INFO, event="late_check", month=previous, status="not_due")
            return EXIT_OK
        with tempfile.TemporaryDirectory(prefix="crowding-late-") as tmp:
            uploads = _check_uploads(store, cfg, deps.saved_at, today, Path(tmp))
    except Exception as e:
        _note(logging.ERROR, event="late_check_failed", error=_safe(e))
        return EXIT_FAILED
    days = set(month_days(previous))
    if any(days <= u.dates for u in uploads):
        _note(logging.INFO, event="late_check", month=previous, status="present")
        return EXIT_OK
    _note(logging.ERROR, event="file_late", month=previous,
          message=f"no upload holds every day of {previous}, and it is due by the 10th")
    return EXIT_FAILED


# --- Command line ------------------------------------------------------------------------


class _JsonLines(logging.Formatter):
    """`{"severity", "logger", ...}`: a JSON message's fields, or its text. Never a
    traceback."""

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        try:
            fields = json.loads(message)
        except ValueError:
            fields = None
        if not isinstance(fields, dict):
            fields = {"message": message}
        return json.dumps({**fields, "severity": record.levelname, "logger": record.name},
                          sort_keys=True, default=str)


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):   # argparse would print plain text and exit
        raise _UsageError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m crowding.job",
                     description="Score saved crowding forecasts, refit, save and serve.")
    parser.add_argument("--bucket", required=True, help="gs://<bucket> or file:///<path>")
    parser.add_argument("--dry-run", action="store_true", help="check and fit; write nothing")
    parser.add_argument("--correct", metavar="FORECAST_ID")
    parser.add_argument("--reason", metavar="TEXT")
    parser.add_argument("--check-late", action="store_true",
                        help="only check that last month's file has arrived")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--method", type=Path, default=DEFAULT_METHOD)
    parser.add_argument("--network", type=Path, default=DEFAULT_NETWORK)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="station fits at once (default 4: projected, not measured)")
    return parser


def local_saved_at(store: Store, name: str) -> datetime:
    """A SavedAt for a file:// bucket: the object's time, which create-only objects
    never change."""
    found = [obj for obj in store.list(name) if obj.name == name]
    if not found:
        raise FileNotFoundError(f"no such object: {name}")
    return found[0].updated


def _code_commit(dry_run: bool) -> str:
    """GIT_SHA in the job image (40 lower-case hex, surrounding whitespace ignored);
    otherwise this checkout's commit, which must be clean unless nothing is written."""
    commit = os.environ.get("GIT_SHA", "").strip()
    if commit:
        if not _GIT_SHA.fullmatch(commit):
            raise CheckFailed("GIT_SHA must be a full commit: 40 lowercase hex characters")
        return commit
    identity = run_identity(_PACKAGE)
    if identity["dirty"] and not dry_run:
        raise CheckFailed("the crowding code is dirty: commit it, so each forecast can say "
                          "which code made it")
    return identity["code_commit"]


def _default_deps(bucket: str, store: Store, args) -> Deps:
    saved_at = gcs_saved_at(bucket[len("gs://"):].rstrip("/")) if bucket.startswith(
        "gs://") else local_saved_at
    commit = "" if args.check_late else _code_commit(args.dry_run)
    return Deps(now=lambda: datetime.now(timezone.utc), saved_at=saved_at,
                code_commit=commit, workers=args.workers)


def main(argv: list[str] | None = None, *, deps: Deps | None = None) -> int:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonLines())
    package = logging.getLogger("crowding")
    saved = (package.level, package.propagate)
    package.addHandler(handler)
    package.setLevel(logging.INFO)
    package.propagate = False

    def warn(message, category, *args, **kwargs):   # never the text: it can quote data
        _note(logging.WARNING, event="python_warning", category=category.__name__)

    try:
        with warnings.catch_warnings():
            warnings.showwarning = warn
            return _main(argv, deps)
    finally:
        package.removeHandler(handler)
        package.setLevel(saved[0])
        package.propagate = saved[1]


def _main(argv: list[str] | None, deps: Deps | None) -> int:
    try:
        args = _parser().parse_args(argv)
        if (args.correct is None) != (args.reason is None):
            raise _UsageError("--correct and --reason go together")
        if args.check_late and (args.correct or args.dry_run):
            raise _UsageError("--check-late runs alone")
        if args.workers < 1:
            raise _UsageError("--workers must be at least 1")
        try:
            store = open_store(args.bucket)   # checks the URI only
        except ValueError:
            raise _UsageError("--bucket must be gs://<bucket> or file:///<path>") from None
    except _UsageError as e:
        _note(logging.ERROR, event="job_failed", exit_code=EXIT_USAGE,
              error=f"bad arguments: {e}")
        return EXIT_USAGE
    try:
        deps = deps or _default_deps(args.bucket, store, args)
        if args.check_late:
            cfg = yaml.safe_load(Path(args.config).read_bytes())
            return check_late(store, cfg=cfg, deps=deps)
        inputs = load_inputs(args.config, args.method, args.network)
    except Exception as e:
        _note(logging.ERROR, event="job_failed", exit_code=EXIT_FAILED, error=_safe(e))
        return EXIT_FAILED
    return run(store, inputs, deps, dry_run=args.dry_run, correct=args.correct,
               reason=args.reason)


if __name__ == "__main__":
    sys.exit(main())
