"""The monthly crowding job (crowding/job.py). All made up.

Every run goes through the real file checks, `combine_and_write`, `History`, the label
thresholds, `reconstruct`, the table and the archive. Only the station fit is replaced:
by default it returns the past average, so no SARIMA or Prophet model is fitted. One
test at the end runs a real SARIMA fit.
"""
import functools
import hashlib
import json
import logging
import math
import shutil
import subprocess
import sys
from concurrent.futures.process import BrokenProcessPool
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
import yaml

from crowding import job
from crowding import sections as sections_module
from crowding.archive import (
    CURRENT,
    SCORECARD,
    build_scorecard,
    check_current,
    forecast_folder,
    load_forecasts,
    official,
)
from crowding.contract import is_sunday_service, load_config, month_days
from crowding.stations import STATIONS, StationForecast, baseline_stations
from crowding.upload import read_uploads, upload_file
from machine_learning_files.cloud_store import LocalStorage

PT = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc
COMMIT = "a" * 40
NETWORK_DOC = json.loads(Path("tests/fixtures/crowding/gtfs_small_network.json").read_text())


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def at(year, month, day, hour=10):
    return datetime(year, month, day, hour, 0, tzinfo=PT)


def iso(days):
    return [d.isoformat() for d in days]


def days_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


# --- Inputs ------------------------------------------------------------------------


def network_bytes(**changes) -> bytes:
    """The small network, published 2026-10-01 and valid from September 2026 to 2027."""
    doc = {**NETWORK_DOC, "published_on": "2026-10-01", "valid_from": "2026-09-01",
           "valid_to": "2027-12-31", **changes}
    return (json.dumps(doc, indent=1) + "\n").encode()


NET_A = network_bytes()
NET_B = network_bytes(published_on="2026-12-20")    # a later schedule, another hash


def config():
    cfg = load_config()
    cfg["source_contract"]["confirmed"] = True
    cfg["history_start"] = "2026-08-01"
    return cfg


def method_for(net, kind="stations"):
    return {"method": kind,
            "station_spec": {"kind": "sarima", "params": {
                "order": [1, 0, 1], "seasonal_order": [0, 1, 1, 7], "fourier_k": 2}},
            "share_weeks": 2, "share_alpha": 1, "baseline_days": 2,
            "network_sha256": sha(net), "code_commit": "b" * 40, "reports_sha256": {}}


def inputs_for(net=NET_A, kind="stations", cfg=None, method=None):
    method = method_for(net, kind) if method is None else method
    return job.Inputs(cfg=config() if cfg is None else cfg, cfg_sha256="c" * 64,
                      method=method, method_sha256=sha(json.dumps(method).encode()),
                      network=net)


# --- Made-up raw files ---------------------------------------------------------------

API = {"12": "12TH", "CL": "COLS", "EM": "EMBR", "MT": "MONT", "OA": "OAKL"}
RIDING = list(API)
HOURS = (6, 8, 9, 25)          # 25 is 1 AM, dated the next calendar day

FILES = {   # calendar dates first..last, and a month whose riders are revised
    "2026_aug_oct": (date(2026, 8, 1), date(2026, 10, 31), None),
    "2026_aug_nov": (date(2026, 8, 1), date(2026, 11, 30), None),
    "2026_11": (date(2026, 11, 1), date(2026, 11, 30), None),
    "2026_12": (date(2026, 12, 1), date(2026, 12, 31), None),
    "2027_01": (date(2027, 1, 1), date(2027, 1, 31), None),
    "2027_v1": (date(2027, 1, 1), date(2027, 3, 31), None),
    "2027_v2_january_revised": (date(2027, 1, 1), date(2027, 3, 31), "2027-01"),
}


@functools.cache
def sunday_service_days():
    """The config's Sunday-service holidays, which ride like Sundays."""
    cfg = config()
    return frozenset(d for d in days_between(date(2026, 7, 1), date(2027, 12, 31))
                     if is_sunday_service(d, cfg))


def riders(service_day, i, j, hour, revised):
    sunday = service_day.weekday() == 6 or service_day in sunday_service_days()
    weekly = 0.4 if sunday else {5: 0.6}.get(service_day.weekday(), 1.0)
    level = (20 + 5 * i) * weekly * (1.5 if hour == 8 else 1.0)
    bump = 3 if revised == f"{service_day:%Y-%m}" else 0
    return int(level) + (service_day.toordinal() * 7 + i * 3 + j * 5 + hour) % 4 + 1 + bump


def station_riders(days):
    """Every made-up rider starting on these service days, 12-3 AM trips included."""
    return sum(riders(day, i, j, hour, None) for day in days for hour in HOURS
               for i in range(len(RIDING)) for j in range(len(RIDING)) if i != j)


@functools.cache
def raw_bytes(name: str) -> bytes:
    """A calendar-dated file with no header: date, hour, origin, destination, riders.
    The same day always has the same rows, whichever file it is in."""
    if name == "cut_off":    # December, cut off in the middle of its last row
        return raw_bytes("2026_12")[:-7]
    first, last, revised = FILES[name]
    lines = []
    for day in days_between(first, last):
        for hour in HOURS:
            service = day if hour < 24 else day - timedelta(days=1)
            for i, origin in enumerate(RIDING):
                for j, destination in enumerate(RIDING):
                    if origin != destination:
                        lines.append(f"{day},{hour % 24},{API[origin]},{API[destination]},"
                                     f"{riders(service, i, j, hour, revised)}")
    return ("\n".join(lines) + "\n").encode()


# --- The harness ---------------------------------------------------------------------


class Recording:
    """A LocalStorage that stamps each object's creation time from the harness clock
    (the SavedAt the job is given), and records every write in order."""

    def __init__(self, inner, harness):
        self.inner, self.h = inner, harness

    def list(self, prefix=""):
        return self.inner.list(prefix)

    def download(self, name, dest):
        return self.inner.download(name, dest)

    def read_bytes(self, name):
        return self.inner.read_bytes(name)

    def upload(self, src, name, *, if_generation_match=None):
        info = self.inner.upload(src, name, if_generation_match=if_generation_match)
        self._made(name)
        return info

    def write_bytes(self, name, data, *, if_generation_match):
        if self.h.write_hook:
            self.h.write_hook(self.h, name)
        info = self.inner.write_bytes(name, data, if_generation_match=if_generation_match)
        self._made(name)
        return info

    def delete(self, name, *, if_generation_match=None):
        self.inner.delete(name, if_generation_match=if_generation_match)
        self.h.created.pop(name, None)

    def _made(self, name):
        self.h.created.setdefault(name, self.h.now)
        self.h.events.append(("write", name))


class Harness:
    def __init__(self, root: Path, created=None):
        self.root = root
        self.created = dict(created or {})
        self.events = []
        self.now = None
        self.inner = LocalStorage(root / "bucket")
        self.store = Recording(self.inner, self)
        self.scale = 1.0
        self.fit_hook = None
        self.write_hook = None

    def clone(self, root: Path) -> "Harness":
        shutil.copytree(self.root / "bucket", root / "bucket")
        return Harness(root, self.created)

    def saved_at(self, store, name):
        return self.created[name]

    def fit(self, history, days, spec, cfg, workers=1):
        """The past average in place of a fitted model."""
        self.events.append(("fit", history.cutoff))
        rows = baseline_stations(history, days, 2, cfg)
        rows["riders"] = rows["riders"] * self.scale
        if self.fit_hook:
            rows = self.fit_hook(rows)
        return StationForecast(rows, {s: () for s in STATIONS})

    def deps(self, **changes):
        return job.Deps(**{"now": lambda: self.now, "saved_at": self.saved_at,
                           "code_commit": COMMIT, "fit": self.fit, "workers": 1, **changes})

    def upload(self, name, when, data=None):
        self.now = when
        path = self.root / "files" / f"{name}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw_bytes(name) if data is None else data)
        return upload_file(self.store, path, source_url="https://example.com/made-up.csv",
                           downloaded_on=when.date())

    def run(self, when, *, upload=(), net=NET_A, kind="stations", cfg=None, method=None,
            deps=None, **options) -> int:
        for i, name in enumerate(upload):
            self.upload(name, when - timedelta(hours=1) + timedelta(minutes=i))
        self.now = when
        self.events = []
        return job.run(self.store, inputs_for(net, kind, cfg, method),
                       deps or self.deps(), **options)

    def current(self):
        found = self.inner.read_bytes(CURRENT)
        return None if found is None else found[0]

    def loaded(self):
        return load_forecasts(self.inner, self.saved_at)

    def forecasts(self, **match):
        return [f for f in self.loaded()
                if all(f.manifest[key] == value for key, value in match.items())]

    def scores(self, month):
        """The scores of `month`'s official forecast, oldest first."""
        chosen = official(self.loaded(), month)
        found = [json.loads(self.inner.read_bytes(o.name)[0])
                 for o in self.inner.list(f"scores/{chosen.forecast_id}/")]
        return sorted(found, key=lambda s: s["scored_at"])

    def snapshot(self, prefix=""):
        return {o.name: (self.inner.read_bytes(o.name), o.generation)
                for o in self.inner.list(prefix)}


def nothing_saved_but_the_scorecard(h, before):
    """Since ruling R70, a run that fails after scoring still publishes the scorecard.
    Everything else is as it was, and the scorecard is exactly the one built from the
    bucket."""
    after = h.snapshot()
    card = after.pop(SCORECARD, None)
    if card is not None and card != before.get(SCORECARD):
        assert json.loads(card[0][0]) == build_scorecard(h.inner, forecasts=h.loaded())
    return after == {k: v for k, v in before.items() if k != SCORECARD}


def served_ids(current_bytes):
    return [t["object"].split("/")[-1].removesuffix(".json")
            for t in json.loads(current_bytes)["tables"]]


def json_lines(caplog, logger="crowding.job"):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == logger]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """One good run: data through November, run on 2026-12-08."""
    h = Harness(tmp_path_factory.mktemp("base"))
    assert h.run(at(2026, 12, 8), upload=["2026_aug_nov"]) == 0
    return h


@pytest.fixture
def after_base(base, tmp_path):
    return base.clone(tmp_path)


@pytest.fixture
def fresh(tmp_path):
    """No runs yet; data through November is uploaded."""
    h = Harness(tmp_path)
    h.upload("2026_aug_nov", at(2026, 12, 8, 9))
    return h


# --- A sequence of monthly runs --------------------------------------------------------

TIMELINE = [   # when, files uploaded just before, the job's network
    (at(2026, 11, 8), ["2026_aug_oct"], NET_A),
    (at(2026, 12, 8), ["2026_11"], NET_A),
    (at(2027, 1, 8), ["2026_12"], NET_B),
    (at(2027, 2, 8), ["2027_01"], NET_B),
]


@pytest.fixture(scope="module")
def timeline(tmp_path_factory):
    h = Harness(tmp_path_factory.mktemp("timeline"))
    h.runs = []
    real = sections_module.reconstruct
    with pytest.MonkeyPatch.context() as mp:
        def spy(trips, network, cfg):
            days = sorted({pd.Timestamp(d).date() for d in trips["service_date"].unique()})
            h.reconstructs.append((network.sha256, days))
            return real(trips, network, cfg)

        mp.setattr(sections_module, "reconstruct", spy)
        for when, files, net in TIMELINE:
            h.reconstructs = []
            code = h.run(when, upload=files, net=net)
            h.runs.append({"code": code, "events": h.events, "current": h.current(),
                           "reconstructs": h.reconstructs})
    return h


def test_every_monthly_run_succeeds(timeline):
    assert [r["code"] for r in timeline.runs] == [0, 0, 0, 0]


def test_november_as_latest_month_gives_january_and_the_rest_of_december(timeline):
    created = "2026-12-08T18:00:00Z"
    made = [f for f in timeline.loaded() if f.manifest["created_at"] == created]
    kinds = {(f.manifest["forecast_type"], f.manifest["month"]): f.manifest for f in made}
    assert set(kinds) == {("month_ahead", "2027-01"), ("refreshed", "2026-12")}
    january = kinds[("month_ahead", "2027-01")]
    assert january["target_dates"] == iso(month_days("2027-01"))
    assert january["cutoff"] == "2026-11-30" and january["corrects"] is None
    december = kinds[("refreshed", "2026-12")]
    assert december["target_dates"] == iso(days_between(date(2026, 12, 9), date(2026, 12, 31)))
    assert december["cutoff"] == "2026-11-30"
    # Served after that run: December's month-ahead (from November) and January's.
    served = served_ids(timeline.runs[1]["current"])
    by_id = {f.forecast_id: f.manifest for f in timeline.loaded()}
    assert [(by_id[i]["forecast_type"], by_id[i]["month"]) for i in served] == [
        ("month_ahead", "2026-12"), ("month_ahead", "2027-01")]


def test_a_november_only_file_can_create_januarys_forecast(timeline):
    january = official(timeline.loaded(), "2027-01")
    months = january.manifest["input_hashes"]["months"]
    assert months["2026-11"]["raw_sha256"] == sha(raw_bytes("2026_11"))
    assert months["2026-10"]["raw_sha256"] == sha(raw_bytes("2026_aug_oct"))


def test_december_scores_30_days_then_january_completes_all_31(timeline):
    scores = timeline.scores("2026-12")
    assert [s["status"] for s in scores] == ["original", "completed"]
    assert [len(s["days"]) for s in scores] == [30, 31]
    assert [s["left_out"] for s in scores] == [["2026-12-31"], []]
    assert scores[0]["data"]["body_sha256"] == scores[1]["data"]["body_sha256"]
    assert scores[0]["data"]["raw_sha256"] == sha(raw_bytes("2026_12"))
    # The actuals hold every rider, including December 31's 12-3 AM trips, which only
    # January's file has. All of the forecast's days are live (saved in November).
    for score in scores:
        days = [date.fromisoformat(d) for d in score["days"]]
        actual = score["live"]["metrics"]["method"]["station_day"]["actual"]
        assert score["backtest"] is None and actual == station_riders(days)


def test_a_forecast_saved_with_an_old_network_is_scored_with_it(timeline):
    january = official(timeline.loaded(), "2027-01")
    assert january.manifest["network_sha256"] == sha(NET_A)
    [score] = timeline.scores("2027-01")
    assert score["network_sha256"] == sha(NET_A)
    # The run that scored it used NET_B for its own forecasts ...
    march = official(timeline.loaded(), "2027-03")
    assert march.manifest["network_sha256"] == sha(NET_B)
    # ... and reconstructed January's actuals with NET_A.
    january_days = days_between(date(2027, 1, 1), date(2027, 1, 30))
    assert (sha(NET_A), january_days) in timeline.runs[3]["reconstructs"]


def test_scores_are_saved_before_any_refit(timeline):
    for run in timeline.runs[1:]:
        events = run["events"]
        scored = [i for i, e in enumerate(events)
                  if e[0] == "write" and e[1].startswith("scores/")]
        fits = [i for i, e in enumerate(events) if e[0] == "fit"]
        assert scored and fits and max(scored) < min(fits)


def test_served_tables_are_month_ahead_only_and_never_overlap(timeline):
    current = json.loads(timeline.runs[-1]["current"])
    check_current(current)
    by_id = {f.forecast_id: f.manifest for f in timeline.loaded()}
    served = [by_id[i] for i in served_ids(timeline.runs[-1]["current"])]
    assert [(m["forecast_type"], m["month"]) for m in served] == [
        ("month_ahead", "2026-12"), ("month_ahead", "2027-01"),
        ("month_ahead", "2027-02"), ("month_ahead", "2027-03")]
    assert timeline.forecasts(forecast_type="refreshed")     # saved, but never served
    for entry, manifest in zip(current["tables"], served):
        assert entry["first_date"] == manifest["target_dates"][0]
        assert entry["last_date"] == manifest["target_dates"][-1]
        copy = timeline.inner.read_bytes(entry["object"])[0]
        assert sha(copy) == entry["sha256"] == manifest["files"]["table.json"]


def test_the_scorecard_lists_every_forecast_and_score(timeline):
    card = json.loads(timeline.inner.read_bytes(SCORECARD)[0])
    assert card == build_scorecard(timeline.inner, forecasts=timeline.loaded())
    december = card["months"]["2026-12"]
    assert december[0]["official"] is True and len(december[0]["scores"]) == 2


def test_a_refreshed_forecast_is_scored_completed_when_its_last_day_arrives(timeline):
    [november] = timeline.forecasts(forecast_type="refreshed", month="2026-11")
    found = sorted((json.loads(timeline.inner.read_bytes(o.name)[0])
                    for o in timeline.inner.list(f"scores/{november.forecast_id}/")),
                   key=lambda s: s["scored_at"])
    assert [s["status"] for s in found] == ["original", "completed"]
    assert found[0]["days"] == iso(days_between(date(2026, 11, 9), date(2026, 11, 29)))
    assert found[1]["days"] == iso(days_between(date(2026, 11, 9), date(2026, 11, 30)))


# --- A revised file --------------------------------------------------------------------


@pytest.fixture(scope="module")
def revised(tmp_path_factory):
    h = Harness(tmp_path_factory.mktemp("revised"))
    h.codes = [h.run(at(2026, 12, 8), upload=["2026_aug_nov"]),
               h.run(at(2027, 1, 8), upload=["2026_12"])]
    h.before = h.snapshot("scores/")
    h.codes.append(h.run(at(2027, 4, 8), upload=["2027_v1"]))
    h.middle = h.snapshot("scores/")
    h.codes.append(h.run(at(2027, 4, 9), upload=["2027_v2_january_revised"]))
    return h


def test_revised_file_keeps_the_original_score(revised):
    assert revised.codes == [0, 0, 0, 0]
    # both files run through March, so neither month has an open last day
    assert [s["status"] for s in revised.scores("2027-01")] == ["original", "revised"]
    assert [s["status"] for s in revised.scores("2027-02")] == ["original"]
    assert [len(s["days"]) for s in revised.scores("2027-01")] == [31, 31]


def test_a_revision_leaves_every_earlier_score_unchanged(revised):
    after = revised.snapshot("scores/")
    assert {k: v for k, v in after.items() if k in revised.middle} == revised.middle
    january = revised.scores("2027-01")
    assert january[0]["data"]["raw_sha256"] == sha(raw_bytes("2027_v1"))
    assert january[1]["data"]["raw_sha256"] == sha(raw_bytes("2027_v2_january_revised"))


# --- A month-ahead forecast saved late: live and backtest rows ---------------------------


@pytest.fixture(scope="module")
def late(tmp_path_factory):
    """November's file is late, so December's month-ahead forecast is saved on December 8.
    Its forecasts are 30% too high, so its scores are bad."""
    h = Harness(tmp_path_factory.mktemp("late"))
    h.scale = 1.3
    h.codes = [h.run(at(2026, 12, 8), upload=["2026_aug_oct"]),
               h.run(at(2027, 1, 8), upload=["2026_11", "2026_12"])]
    return h


def test_live_and_backtest_rows_stay_separate(late):
    assert late.codes == [0, 0]
    [score] = late.scores("2026-12")
    assert score["backtest"]["days"] == iso(days_between(date(2026, 12, 1), date(2026, 12, 8)))
    assert score["live"]["days"] == iso(days_between(date(2026, 12, 9), date(2026, 12, 30)))
    live, backtest = score["live"]["metrics"], score["backtest"]["metrics"]
    for metrics, days in ((live, 22), (backtest, 8)):
        assert set(metrics) == {"method", "baseline"}
        for method in metrics.values():
            assert set(method) == {"station_day", "section", "labels"}
            assert method["station_day"]["actual"] > 0
    assert live["method"]["station_day"]["actual"] != backtest["method"]["station_day"]["actual"]


def test_bad_scores_stay_visible(late):
    [score] = late.scores("2026-12")
    assert score["live"]["metrics"]["method"]["station_day"]["wape"] > 20
    card = json.loads(late.inner.read_bytes(SCORECARD)[0])
    [entry] = [e for e in card["months"]["2026-12"] if e["official"]]
    assert entry["scores"] == [score]


def test_metrics_are_finite_numbers_in_objects(late):
    [score] = late.scores("2026-12")

    def walk(value):
        assert isinstance(value, dict)
        for item in value.values():
            if isinstance(item, dict):
                walk(item)
            else:
                assert isinstance(item, (int, float)) and not isinstance(item, bool)
                assert math.isfinite(item)

    walk(score["live"]["metrics"])
    walk(score["backtest"]["metrics"])


# --- Failures keep the last good table ------------------------------------------------


def test_bad_upload_keeps_last_good_table(after_base, caplog):
    good = after_base.current()
    forecasts = after_base.snapshot("forecasts/")
    caplog.set_level(logging.INFO)
    code = after_base.run(at(2027, 1, 8), upload=["cut_off"])
    assert code == 1 and after_base.current() == good
    assert after_base.snapshot("forecasts/") == forecasts
    [error] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "columns" in error["error"]


def test_a_second_run_with_nothing_new_saves_nothing(after_base):
    before = after_base.snapshot()
    assert after_base.run(at(2026, 12, 9)) == 0
    assert after_base.snapshot() == before


def test_a_dry_run_writes_nothing(fresh, caplog):
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8), dry_run=True) == 0
    assert fresh.snapshot() == before
    ready = [line for line in json_lines(caplog) if line.get("event") == "forecast_ready"]
    assert sorted((r["forecast_type"], r["month"]) for r in ready) == [
        ("month_ahead", "2027-01"), ("refreshed", "2026-12")]


def test_reuploading_the_same_file_leaves_the_stored_copy_unchanged(fresh):
    before = fresh.snapshot("raw/")
    result = fresh.upload("2026_aug_nov", at(2026, 12, 8, 9))
    assert result["status"] == "already_stored"
    assert fresh.snapshot("raw/") == before
    assert fresh.run(at(2026, 12, 8)) == 0
    assert fresh.snapshot("raw/") == before


@pytest.mark.parametrize("changes", [
    {"published_on": None},
    {"published_on": "2026-12-08"},           # the day the forecast is made: not earlier
    {"valid_to": "2027-01-30"},               # January 31 isn't covered
    {"valid_from": "2026-12-10"},             # December 9 isn't covered
])
def test_a_schedule_that_isnt_known_in_time_or_doesnt_cover_the_days_exits_1(
        fresh, changes, caplog):
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    net = network_bytes(**changes)
    assert fresh.run(at(2026, 12, 8), net=net) == 1
    assert nothing_saved_but_the_scorecard(fresh, before)
    assert not [e for e in fresh.events if e[0] == "fit"]     # refused before fitting
    [error] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "ask the user" in error["error"]


def test_the_method_file_must_match_the_network(fresh):
    before = fresh.snapshot()
    assert fresh.run(at(2026, 12, 8), method=method_for(NET_B)) == 1
    assert fresh.snapshot() == before


def test_the_source_must_be_confirmed(fresh, caplog):
    cfg = config()
    cfg["source_contract"]["confirmed"] = False
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8), cfg=cfg) == 1
    assert fresh.snapshot() == before
    [error] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "confirmed" in error["error"]


@pytest.mark.parametrize("name, hook", [
    ("a station missing", lambda rows: rows[rows["station"] != "EM"].reset_index(drop=True)),
    ("a negative value", lambda rows: rows.assign(riders=np.where(
        rows.index == 3, -1.0, rows["riders"]))),
    ("a value that isn't finite", lambda rows: rows.assign(riders=np.where(
        rows.index == 3, np.nan, rows["riders"]))),
    ("twice the riders", lambda rows: rows.assign(riders=rows["riders"] * 2)),
    ("under half the riders", lambda rows: rows.assign(riders=rows["riders"] * 0.4)),
    ("a repeated station-day", lambda rows: pd.concat([rows, rows.iloc[:1]],
                                                      ignore_index=True)),
])
def test_output_checks_fail_closed(fresh, name, hook):
    fresh.fit_hook = hook
    before = fresh.snapshot()
    assert fresh.run(at(2026, 12, 8)) == 1, name
    assert nothing_saved_but_the_scorecard(fresh, before)


def test_riders_lost_while_splitting_fail_the_run(fresh, monkeypatch):
    real = sections_module.split

    def lossy(stations, shares, cfg):
        trips = real(stations, shares, cfg)
        trips.loc[trips.index[0], "riders"] += 0.5
        return trips

    monkeypatch.setattr(sections_module, "split", lossy)
    before = fresh.snapshot()
    assert fresh.run(at(2026, 12, 8)) == 1
    assert nothing_saved_but_the_scorecard(fresh, before)


def test_unassigned_riders_fail_the_run(fresh, monkeypatch):
    real = sections_module.reconstruct
    calls = []

    def leaky(trips, network, cfg):
        result = real(trips, network, cfg)
        calls.append(1)
        return type(result)(result.sections, result.same_station, result.clamped, -1e-3)

    monkeypatch.setattr(sections_module, "reconstruct", leaky)
    before = fresh.snapshot()
    assert fresh.run(at(2026, 12, 8)) == 1
    assert calls and nothing_saved_but_the_scorecard(fresh, before)


def raised_inside_crowding(error):
    """A function that raises `error` from a frame that looks like crowding's own code,
    as an import inside crowding/stations.py would."""
    space = {"error": error}
    exec(compile("def broken(rows):\n    raise error\n", job.__file__, "exec"), space)
    return space["broken"]


@pytest.mark.parametrize("error", [
    ImportError("No module named 'cmdstanpy' (from /Users/someone/secret/site-packages)"),
    BrokenProcessPool("a worker died in /Users/someone/secret"),
])
def test_a_broken_install_or_pool_fails_the_whole_run(fresh, error, caplog):
    fresh.fit_hook = raised_inside_crowding(error)
    before = fresh.snapshot()
    caplog.set_level(logging.DEBUG)
    assert fresh.run(at(2026, 12, 8)) == 1
    assert nothing_saved_but_the_scorecard(fresh, before)
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert type(error).__name__ in line["error"]
    assert "secret" not in caplog.text and "Traceback" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


def test_the_largest_station_day_forecast_is_reported(fresh, caplog):
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 0
    largest = [line for line in json_lines(caplog) if line.get("event") == "largest_forecast"]
    assert sorted((line["forecast_type"], line["month"]) for line in largest) == [
        ("month_ahead", "2027-01"), ("refreshed", "2026-12")]
    for line in largest:
        assert line["station"] in RIDING and line["past_max"] > 0
        assert line["ratio"] == pytest.approx(line["forecast"] / line["past_max"])


def test_data_before_history_start_is_refused():
    class Early:
        first_day = date(2026, 7, 31)

    with pytest.raises(job.CheckFailed, match="history_start"):
        job.check_history_start(Early(), config())


# --- Partial runs, races and the lock -------------------------------------------------


def test_a_run_stopped_before_manifest_json_changes_nothing_riders_see(fresh):
    def crash(h, name):
        if name.endswith("/manifest.json"):
            raise RuntimeError("the run was stopped")

    fresh.write_hook = crash
    assert fresh.run(at(2026, 12, 8)) == 1
    assert fresh.current() is None
    folders = {o.name.rsplit("/", 1)[0] for o in fresh.inner.list("forecasts/")}
    assert folders and not fresh.loaded()
    assert all(s.reason == "incomplete" for s in fresh.loaded().skipped)

    fresh.write_hook = None                     # the retry saves under a new ID
    assert fresh.run(at(2026, 12, 8, 11)) == 0
    january = official(fresh.loaded(), "2027-01")
    assert forecast_folder(january.manifest).rstrip("/") not in folders
    assert served_ids(fresh.current()) == [january.forecast_id]


def test_a_retry_in_the_same_second_still_gets_a_new_id(fresh):
    def crash(h, name):
        if name.endswith("/manifest.json"):
            raise RuntimeError("the run was stopped")

    fresh.write_hook = crash
    assert fresh.run(at(2026, 12, 8)) == 1
    fresh.write_hook = None
    assert fresh.run(at(2026, 12, 8)) == 0      # the same clock reading
    assert official(fresh.loaded(), "2027-01") is not None


def test_a_race_on_current_json_exits_3(fresh):
    def race(h, name):
        if name == CURRENT:
            h.write_hook = None
            h.inner.write_bytes(CURRENT, b'{"tables":[]}\n', if_generation_match=None)

    fresh.write_hook = race
    assert fresh.run(at(2026, 12, 8)) == 3
    assert fresh.current() == b'{"tables":[]}\n'


def test_a_race_on_the_scorecard_exits_3(fresh):
    def race(h, name):
        if name == SCORECARD:
            h.write_hook = None
            h.inner.write_bytes(SCORECARD, b"{}\n", if_generation_match=None)

    fresh.write_hook = race
    assert fresh.run(at(2026, 12, 8)) == 3


def test_only_one_run_at_a_time(fresh, caplog):
    fresh.inner.write_bytes(job.LOCK, b'{"created_at": "2026-12-08T17:00:00Z"}\n',
                            if_generation_match=0)
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 3
    assert fresh.snapshot() == before
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert job.LOCK in line["error"]


def test_the_lock_is_released_after_a_run(fresh):
    assert fresh.run(at(2026, 12, 8)) == 0
    assert fresh.inner.read_bytes(job.LOCK) is None
    fresh.fit_hook = lambda rows: rows.assign(riders=rows["riders"] * 9)
    assert fresh.run(at(2027, 1, 8), upload=["2026_12"]) == 1
    assert fresh.inner.read_bytes(job.LOCK) is None


def test_a_month_ahead_that_isnt_official_after_saving_is_not_served(after_base,
                                                                    monkeypatch):
    """Another run saved January's forecast first, after this run looked. This run's
    forecast is saved but isn't official, so it exits 1 and serves nothing new."""
    january = official(after_base.loaded(), "2027-01")
    good = after_base.current()
    looked = []

    def stale(forecasts, month):
        looked.append(month)
        if month == "2027-01" and looked.count(month) == 1:
            return None                      # what the plan saw before the other run
        return official(forecasts, month)

    monkeypatch.setattr(job, "official", stale)
    assert after_base.run(at(2026, 12, 9)) == 1
    assert after_base.current() == good
    assert official(after_base.loaded(), "2027-01").forecast_id == january.forecast_id
    assert len(after_base.forecasts(forecast_type="month_ahead", month="2027-01")) == 2


def test_a_damaged_official_folder_stops_the_month(after_base):
    """A correction for all of January is saved and served, then the official folder is
    damaged. The next run exits 1, saves no January month-ahead forecast and leaves
    current.json alone; the scorecard says the official forecast is unknown."""
    january = official(after_base.loaded(), "2027-01")
    assert after_base.run(at(2026, 12, 10), correct=january.forecast_id,
                          reason="a made-up bug") == 0
    good = after_base.current()
    folder = forecast_folder(january.manifest)
    after_base.inner.write_bytes(folder + "thresholds.json", b"{}", if_generation_match=None)
    month_ahead = after_base.snapshot("forecasts/month_ahead/2027-01/")
    assert after_base.run(at(2026, 12, 11)) == 1
    assert after_base.snapshot("forecasts/month_ahead/2027-01/") == month_ahead
    assert after_base.current() == good
    card = json.loads(after_base.inner.read_bytes(SCORECARD)[0])
    assert [e["official"] for e in card["months"]["2027-01"]] == [None]


def test_a_failed_score_doesnt_stop_the_others(tmp_path, caplog):
    """An unreadable earlier score for one forecast: the others are still scored, the
    rest of the run still happens, and the run exits 1 so someone looks."""
    h = Harness(tmp_path)
    assert h.run(at(2026, 11, 8), upload=["2026_aug_oct"]) == 0
    [november] = h.forecasts(forecast_type="refreshed", month="2026-11")
    h.inner.write_bytes(f"scores/{november.forecast_id}/{'f' * 64}.json", b"{",
                        if_generation_match=0)
    caplog.set_level(logging.INFO)
    assert h.run(at(2027, 1, 8), upload=["2026_11", "2026_12"]) == 1
    failed = [line for line in json_lines(caplog) if line.get("event") == "score_failed"]
    assert [line["forecast_id"] for line in failed] == [november.forecast_id]
    assert [s["status"] for s in h.scores("2026-12")] == ["original"]
    assert official(h.loaded(), "2027-02") is not None            # still refitted
    assert served_ids(h.current())[-1] == official(h.loaded(), "2027-02").forecast_id


# --- Corrections -----------------------------------------------------------------------


def test_a_correction_is_served_from_the_next_day_and_never_becomes_official(after_base):
    january = official(after_base.loaded(), "2027-01")
    assert after_base.run(at(2027, 1, 10), correct=january.forecast_id,
                          reason="a made-up bug") == 0
    [fix] = [f for f in after_base.forecasts(month="2027-01") if f.manifest["corrects"]]
    assert fix.manifest["corrects"] == january.forecast_id
    assert fix.manifest["reason"] == "a made-up bug"
    assert fix.manifest["target_dates"] == iso(days_between(date(2027, 1, 11),
                                                            date(2027, 1, 31)))
    assert fix.manifest["cutoff"] == "2026-11-30"
    assert official(after_base.loaded(), "2027-01").forecast_id == january.forecast_id
    tables = json.loads(after_base.current())["tables"]
    assert [(t["first_date"], t["last_date"]) for t in tables] == [
        ("2027-01-01", "2027-01-10"), ("2027-01-11", "2027-01-31")]
    assert served_ids(after_base.current()) == [january.forecast_id, fix.forecast_id]
    # A later ordinary run leaves the correction in place.
    assert after_base.run(at(2027, 1, 11)) == 0
    assert served_ids(after_base.current()) == [january.forecast_id, fix.forecast_id]


def test_only_the_official_forecast_can_be_corrected(after_base):
    [december] = after_base.forecasts(forecast_type="refreshed", month="2026-12")
    before = after_base.snapshot()
    assert after_base.run(at(2026, 12, 10), correct=december.forecast_id,
                          reason="no") == 1
    assert after_base.snapshot() == before


def test_a_correction_needs_a_reason(after_base):
    january = official(after_base.loaded(), "2027-01")
    before = after_base.snapshot()
    assert after_base.run(at(2026, 12, 10), correct=january.forecast_id, reason=None) == 1
    assert after_base.run(at(2026, 12, 10), correct=None, reason="why") == 1
    assert after_base.snapshot() == before


# --- The late-file check -------------------------------------------------------------


@pytest.mark.parametrize("day, uploads, code", [
    (10, [], 0),
    (11, [], 1),
    (11, ["2026_aug_oct"], 1),
    (11, ["2026_aug_nov"], 0),
    (28, ["2026_11"], 0),
])
def test_check_late_exits_1_from_the_11th_while_last_month_is_missing(
        tmp_path, day, uploads, code, caplog):
    h = Harness(tmp_path)
    for name in uploads:
        h.upload(name, at(2026, 12, 1))
    h.now = at(2026, 12, day)
    before = h.snapshot()
    caplog.set_level(logging.INFO)
    assert job.check_late(h.store, cfg=config(), deps=h.deps()) == code
    assert h.snapshot() == before
    errors = [line for line in json_lines(caplog) if line.get("event") == "file_late"]
    assert len(errors) == code
    if code:
        assert errors[0]["month"] == "2026-11"
        assert [r.levelname for r in caplog.records
                if r.name == "crowding.job" and "file_late" in r.getMessage()] == ["ERROR"]


# --- The command line ------------------------------------------------------------------


def stdout_lines(capsys):
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines()]


def test_main_check_late_prints_json_lines(tmp_path, capsys):
    h = Harness(tmp_path)
    h.now = at(2026, 12, 11)
    code = job.main(["--bucket", f"file://{tmp_path / 'bucket'}", "--check-late"],
                    deps=h.deps())
    lines = stdout_lines(capsys)
    assert code == 1
    assert [line["event"] for line in lines if line["severity"] == "ERROR"] == ["file_late"]


@pytest.mark.parametrize("args", [
    ["--correct", "20261208T180000Z-0123abcd"],
    ["--reason", "why"],
    ["--workers", "0"],
])
def test_main_refuses_bad_arguments(tmp_path, capsys, args):
    code = job.main(["--bucket", f"file://{tmp_path}", *args])
    assert code == 2
    [line] = stdout_lines(capsys)
    assert line["severity"] == "ERROR"


def test_python_dash_m_prints_its_logs_as_json_lines_on_stdout(tmp_path):
    """Run as a script, the job's logger must still be under "crowding" (its module is
    __main__ then), or its lines miss stdout."""
    found = subprocess.run(
        [sys.executable, "-m", "crowding.job", "--bucket", f"file://{tmp_path}",
         "--correct", "20261208T180000Z-0123abcd"],
        capture_output=True, text=True, timeout=120)
    assert found.returncode == 2 and found.stderr == ""
    [line] = [json.loads(text) for text in found.stdout.splitlines()]
    assert line["severity"] == "ERROR" and line["logger"] == "crowding.job"


def test_main_runs_the_job_from_files(fresh, tmp_path, capsys):
    paths = {}
    for name in ("config.yaml", "method.json", "network.json"):
        paths[name] = tmp_path / "inputs" / name
        paths[name].parent.mkdir(exist_ok=True)
    paths["config.yaml"].write_text(yaml.safe_dump(config()))
    paths["method.json"].write_text(json.dumps(method_for(NET_A)))
    paths["network.json"].write_bytes(NET_A)
    fresh.now = at(2026, 12, 8)
    before = fresh.snapshot()
    code = job.main(["--bucket", f"file://{fresh.root / 'bucket'}", "--dry-run",
                     "--config", str(paths["config.yaml"]),
                     "--method", str(paths["method.json"]),
                     "--network", str(paths["network.json"])], deps=fresh.deps())
    lines = stdout_lines(capsys)
    assert code == 0 and fresh.snapshot() == before
    assert {line["severity"] for line in lines} <= {"INFO", "WARNING"}
    assert sum(line.get("event") == "forecast_ready" for line in lines) == 2


def test_main_reports_an_unconfirmed_source_as_one_json_line(fresh, capsys):
    fresh.now = at(2026, 12, 8)
    code = job.main(["--bucket", f"file://{fresh.root / 'bucket'}", "--dry-run",
                     "--network", "tests/fixtures/crowding/gtfs_small_network.json",
                     "--method", "tests/fixtures/crowding/gtfs_small_network.json"],
                    deps=fresh.deps())
    lines = stdout_lines(capsys)
    assert code == 1
    assert [line["severity"] for line in lines].count("ERROR") == 1


# --- One real fit ------------------------------------------------------------------------


def test_a_real_sarima_fit_runs_end_to_end(fresh):
    from crowding.stations import forecast_stations

    assert fresh.run(at(2026, 12, 8), deps=fresh.deps(fit=forecast_stations)) == 0
    january = official(fresh.loaded(), "2027-01")
    assert january.manifest["method"] == "stations"
    assert served_ids(fresh.current()) == [january.forecast_id]
    folder = forecast_folder(january.manifest)
    fitted, past = (fresh.inner.read_bytes(folder + name)[0] for name in (
        "method_stations.parquet", "baseline_stations.parquet"))
    assert fitted != past


def test_the_baseline_method_is_used_when_it_shipped(fresh):
    assert fresh.run(at(2026, 12, 8), kind="baseline") == 0
    january = official(fresh.loaded(), "2027-01")
    assert january.manifest["method"] == "baseline"
    assert not [e for e in fresh.events if e[0] == "fit"]
    folder = forecast_folder(january.manifest)
    files = {n: fresh.inner.read_bytes(folder + n)[0] for n in (
        "method_stations.parquet", "baseline_stations.parquet",
        "method_sections.parquet", "baseline_sections.parquet")}
    assert files["method_stations.parquet"] == files["baseline_stations.parquet"]
    assert files["method_sections.parquet"] == files["baseline_sections.parquet"]


# --- Review fixes (task 8b review, rulings R68-R73) -----------------------------------


def lock_body(when):
    stamp = when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (json.dumps({"created_at": stamp}) + "\n").encode()


def test_a_stale_lock_is_taken_over_with_an_error_line(fresh, caplog):
    """A killed run leaves its lock behind. Once it is older than LOCK_MAX_AGE, the next
    run takes it over (R68), says so at ERROR, and releases it at the end."""
    fresh.inner.write_bytes(job.LOCK, lock_body(at(2026, 12, 8) - job.LOCK_MAX_AGE
                                                - timedelta(minutes=1)),
                            if_generation_match=0)
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 0
    assert official(fresh.loaded(), "2027-01") is not None
    assert fresh.inner.read_bytes(job.LOCK) is None
    [line] = [line for line in json_lines(caplog) if line.get("event") == "lock_taken_over"]
    assert [r.levelname for r in caplog.records
            if r.name == "crowding.job" and "lock_taken_over" in r.getMessage()] == ["ERROR"]
    assert line["object"] == job.LOCK and line["age_hours"] > 12


def test_a_lock_younger_than_the_limit_still_exits_3(fresh):
    fresh.inner.write_bytes(job.LOCK, lock_body(at(2026, 12, 8) - job.LOCK_MAX_AGE
                                                + timedelta(minutes=1)),
                            if_generation_match=0)
    before = fresh.snapshot()
    assert fresh.run(at(2026, 12, 8)) == 3
    assert fresh.snapshot() == before


def test_losing_the_race_to_take_over_a_stale_lock_exits_3(fresh):
    """Two runs find the same stale lock; the other one replaces it first."""
    fresh.inner.write_bytes(job.LOCK, lock_body(at(2026, 1, 1)), if_generation_match=0)
    theirs = lock_body(at(2026, 12, 8))
    tries = []

    def other_run_first(h, name):
        if name == job.LOCK:
            tries.append(name)
            if len(tries) == 2:          # our takeover: the other run has just won
                h.inner.write_bytes(job.LOCK, theirs, if_generation_match=None)

    fresh.write_hook = other_run_first
    assert fresh.run(at(2026, 12, 8)) == 3
    assert fresh.inner.read_bytes(job.LOCK)[0] == theirs       # theirs, left alone
    assert fresh.current() is None and not fresh.loaded()


def test_a_lock_that_cant_be_read_exits_1(fresh):
    fresh.inner.write_bytes(job.LOCK, b"not json", if_generation_match=0)
    before = fresh.snapshot()
    assert fresh.run(at(2026, 12, 8)) == 1
    assert fresh.snapshot() == before


def test_a_damaged_official_forecast_for_one_month_doesnt_stop_the_next(tmp_path, caplog):
    """January's official folder is damaged after it is served. February's month-ahead
    forecast is still saved and served; January is skipped with an ERROR line and the run
    exits 1 (R69)."""
    h = Harness(tmp_path)
    assert h.run(at(2026, 12, 8), upload=["2026_aug_nov"]) == 0
    january = official(h.loaded(), "2027-01")
    h.inner.write_bytes(forecast_folder(january.manifest) + "thresholds.json", b"{}",
                        if_generation_match=None)
    caplog.set_level(logging.INFO)
    assert h.run(at(2027, 1, 8), upload=["2026_12"]) == 1
    february = official(h.loaded(), "2027-02")
    assert february is not None
    assert served_ids(h.current()) == [january.forecast_id, february.forecast_id]
    skipped = [line for line in json_lines(caplog) if line.get("event") == "month_not_served"]
    assert [line["month"] for line in skipped] == ["2027-01"]
    assert h.run(at(2027, 1, 9)) == 1                    # still asks for a person
    assert served_ids(h.current()) == [january.forecast_id, february.forecast_id]


def test_serving_is_the_last_write_of_a_run(after_base):
    after_base.events = []
    assert after_base.run(at(2027, 1, 8), upload=["2026_12"]) == 0
    writes = [e[1] for e in after_base.events if e[0] == "write"]
    assert writes[-1] == CURRENT and SCORECARD in writes
    assert writes.index(SCORECARD) < writes.index(CURRENT)


def test_a_new_score_is_on_the_scorecard_when_the_refit_fails(after_base):
    """December is scored, then the refit fails an output check. The run exits 1 and
    leaves current.json alone, but the score is published (R70)."""
    good = after_base.current()
    after_base.fit_hook = lambda rows: rows.assign(riders=rows["riders"] * 9)
    assert after_base.run(at(2027, 1, 8), upload=["2026_12"]) == 1
    assert after_base.current() == good
    saved = after_base.inner.list("scores/")
    assert saved
    card = json.loads(after_base.inner.read_bytes(SCORECARD)[0])
    assert card == build_scorecard(after_base.inner, forecasts=after_base.loaded())
    shown = [s for entries in card["months"].values() for e in entries for s in e["scores"]]
    assert len(shown) == len(saved)
    [december] = [e for e in card["months"]["2026-12"] if e["forecast_type"] == "refreshed"]
    assert december["scores"] and december["waiting_for_data"] is False


def test_a_failed_dry_run_writes_no_scorecard(after_base):
    after_base.fit_hook = lambda rows: rows.assign(riders=rows["riders"] * 9)
    after_base.upload("2026_12", at(2027, 1, 8, 9))
    before = after_base.snapshot()
    assert after_base.run(at(2027, 1, 8), dry_run=True) == 1
    assert after_base.snapshot() == before


@pytest.fixture
def quiet_sundays(monkeypatch):
    """Sundays at a quarter of a weekday, as on real BART, rather than 0.4."""
    def sunday_quarter(service_day, i, j, hour, revised):
        sunday = service_day.weekday() == 6 or service_day in sunday_service_days()
        weekly = 0.25 if sunday else {5: 0.6}.get(service_day.weekday(), 1.0)
        level = (20 + 5 * i) * weekly * (1.5 if hour == 8 else 1.0)
        return int(level) + 1

    raw_bytes.cache_clear()
    monkeypatch.setitem(globals(), "riders", sunday_quarter)
    yield
    raw_bytes.cache_clear()


def test_a_sunday_only_refresh_passes_the_daily_total_check(tmp_path, quiet_sundays):
    """Run on January 30 with December's file: the refresh holds only Sunday the 31st.
    Each day is compared with its own day type, so it passes, and February's month-ahead
    forecast is saved (R71)."""
    h = Harness(tmp_path)
    assert h.run(at(2027, 1, 30), upload=["2026_aug_nov", "2026_12"]) == 0
    [refresh] = h.forecasts(forecast_type="refreshed", month="2027-01")
    assert refresh.manifest["target_dates"] == ["2027-01-31"]
    assert official(h.loaded(), "2027-02") is not None


def test_one_day_far_below_its_own_day_type_fails(fresh, caplog):
    """A single weekday at 0.4 times the riders: the month's average barely moves, but
    the day fails its own day type's check."""
    def one_low_day(rows):
        low = pd.DatetimeIndex(rows["service_date"]) == pd.Timestamp("2027-01-12")
        return rows.assign(riders=np.where(low, rows["riders"] * 0.4, rows["riders"]))

    fresh.fit_hook = one_low_day
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 1
    assert nothing_saved_but_the_scorecard(fresh, before)
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "2027-01-12" in line["error"] and "weekday" in line["error"]


def test_a_day_type_missing_from_the_recent_weeks_fails_closed():
    days = (date(2027, 1, 9),)                         # a Saturday
    rows = pd.DataFrame({"service_date": pd.to_datetime([days[0]] * len(STATIONS)),
                         "station": list(STATIONS), "riders": 1.0})
    with pytest.raises(job.CheckFailed, match="saturday"):
        job._check_rows(rows, days, {"weekday": 50.0, "sunday_holiday": 20.0}, config(),
                        "test")


def test_the_baseline_daily_total_is_checked_too(fresh, monkeypatch, caplog):
    """Only the job's baseline is doubled; the method (the harness fit) is not."""
    real = baseline_stations

    def doubled(history, days, n, cfg):
        rows = real(history, days, n, cfg)
        return rows.assign(riders=rows["riders"] * 2)

    monkeypatch.setattr("crowding.stations.baseline_stations", doubled)
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 1
    assert nothing_saved_but_the_scorecard(fresh, before)
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "(baseline)" in line["error"]


def test_negative_section_riders_fail_the_run(fresh, monkeypatch, caplog):
    real = sections_module.reconstruct

    def negative(trips, network, cfg):
        result = real(trips, network, cfg)
        found = result.sections.copy()
        found.loc[found.index[0], "riders"] = -1.0
        return type(result)(found, result.same_station, result.clamped, result.unassigned)

    monkeypatch.setattr(sections_module, "reconstruct", negative)
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 1
    assert nothing_saved_but_the_scorecard(fresh, before)
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "(stations): section riders" in line["error"]


def test_a_bad_upload_is_skipped_once_a_good_one_is_made_after_it(after_base, caplog):
    """R72: the cut-off file blocks runs until December is uploaded again; then it is
    skipped with an ERROR line and the run goes on."""
    good = after_base.current()
    assert after_base.run(at(2027, 1, 8), upload=["cut_off"]) == 1
    assert after_base.current() == good
    [bad] = [r for r in read_uploads(after_base.inner) if r["filename"] == "cut_off.csv"]
    caplog.set_level(logging.INFO)
    assert after_base.run(at(2027, 1, 9), upload=["2026_12"]) == 0
    skipped = [line for line in json_lines(caplog)
               if line.get("event") == "upload_skipped_invalid"]
    assert [line["object"] for line in skipped] == [bad["object"]]
    assert [r.levelname for r in caplog.records if r.name == "crowding.job"
            and "upload_skipped_invalid" in r.getMessage()] == ["ERROR"]
    assert official(after_base.loaded(), "2027-02") is not None


def test_a_bad_upload_made_after_the_good_ones_still_blocks(after_base):
    after_base.upload("2026_12", at(2027, 1, 8, 8))
    assert after_base.run(at(2027, 1, 8), upload=["cut_off"]) == 1
    assert official(after_base.loaded(), "2027-02") is None


def test_a_stored_file_that_no_longer_matches_its_sha256_always_fails(fresh, caplog):
    """I5: the stored bytes changed. A later good upload doesn't make it go away."""
    [record] = read_uploads(fresh.inner)
    fresh.inner.write_bytes(record["object"], raw_bytes("2026_aug_oct"),
                            if_generation_match=None)
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == 1
    assert fresh.current() is None and not fresh.loaded()
    assert fresh.run(at(2026, 12, 9), upload=["2026_11"]) == 1
    errors = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert len(errors) == 2
    assert all(record["object"] in e["error"] and "sha256" in e["error"] for e in errors)


def test_the_newest_upload_is_chosen_by_creation_time_not_by_name(tmp_path):
    """I4: of two files holding all of January, the one whose object name sorts first
    is uploaded later, so it wins."""
    h = Harness(tmp_path)
    h.upload("2026_aug_nov", at(2027, 4, 8, 6))
    h.upload("2026_12", at(2027, 4, 8, 6))
    # Object names start with the file's sha256, so put the later name first.
    first, last = sorted(["2027_v1", "2027_v2_january_revised"],
                         key=lambda n: sha(raw_bytes(n)), reverse=True)
    h.upload(first, at(2027, 4, 8, 7))
    h.upload(last, at(2027, 4, 8, 8))
    objects = {r["filename"]: r["object"] for r in read_uploads(h.inner)}
    assert objects[f"{last}.csv"] < objects[f"{first}.csv"]
    assert h.run(at(2027, 4, 8)) == 0
    [made] = h.forecasts(forecast_type="month_ahead", month="2027-05")
    months = made.manifest["input_hashes"]["months"]
    assert months["2027-01"]["raw_sha256"] == sha(raw_bytes(last))


@pytest.mark.parametrize("error", [MemoryError(), ConnectionError("the store went away")])
def test_a_memory_or_store_error_while_scoring_stops_the_run(after_base, monkeypatch,
                                                             error, caplog):
    """M2: only a forecast's own data or folder problems are skipped; anything else ends
    the run before the memory-heavy refit."""
    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(job, "_score", broken)
    good = after_base.current()
    caplog.set_level(logging.INFO)
    assert after_base.run(at(2027, 1, 8), upload=["2026_12"]) == 1
    assert not [e for e in after_base.events if e[0] == "fit"]
    assert not [line for line in json_lines(caplog) if line.get("event") == "score_failed"]
    assert after_base.current() == good


def test_no_month_ahead_forecast_is_made_for_a_month_that_has_ended(tmp_path):
    """Data through October, run on January 8: December, L+2, has ended."""
    h = Harness(tmp_path)
    assert h.run(at(2027, 1, 8), upload=["2026_aug_oct"]) == 0
    assert not h.forecasts(month="2026-12")
    assert not [e for e in h.events if e[0] == "fit"]


def test_another_run_saving_the_same_forecast_first_exits_3(fresh, monkeypatch):
    real = job.save_forecast

    def saved_twice(store, bundle):
        real(store, bundle)
        raise job.PreconditionFailed("another run saved it first")

    monkeypatch.setattr(job, "save_forecast", saved_twice)
    assert fresh.run(at(2026, 12, 8)) == 3
    assert fresh.current() is None


def test_a_correction_with_no_day_left_says_so(after_base, caplog):
    january = official(after_base.loaded(), "2027-01")
    before = after_base.snapshot()
    caplog.set_level(logging.INFO)
    assert after_base.run(at(2027, 2, 1), correct=january.forecast_id, reason="late") == 1
    assert after_base.snapshot() == before
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "every day of 2027-01 has begun" in line["error"]


def test_a_correction_whose_cutoff_month_isnt_in_the_files_says_so(after_base, monkeypatch,
                                                                   caplog):
    january = official(after_base.loaded(), "2027-01")
    monkeypatch.setattr(job, "cutoff_for", lambda month: date(2026, 12, 31))
    before = after_base.snapshot()
    caplog.set_level(logging.INFO)
    assert after_base.run(at(2026, 12, 10), correct=january.forecast_id, reason="x") == 1
    assert after_base.snapshot() == before
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert "2026-12, isn't in the files" in line["error"]


# --- The command line's own wiring (M5) ------------------------------------------------


def test_code_commit_takes_a_full_git_sha_from_the_image(monkeypatch):
    monkeypatch.setenv("GIT_SHA", "0123456789abcdef" * 2 + "01234567")
    monkeypatch.setattr(job, "run_identity", lambda path: pytest.fail("not the checkout"))
    assert job._code_commit(dry_run=False) == "0123456789abcdef" * 2 + "01234567"


@pytest.mark.parametrize("value", ["abc123", "A" * 40, "g" * 40, "a" * 41, "a" * 39 + "\n1"])
def test_code_commit_refuses_a_git_sha_that_isnt_40_lowercase_hex(monkeypatch, value):
    monkeypatch.setenv("GIT_SHA", value)
    with pytest.raises(job.CheckFailed, match="GIT_SHA"):
        job._code_commit(dry_run=True)


def test_code_commit_without_git_sha_refuses_a_dirty_checkout_unless_dry(monkeypatch):
    monkeypatch.delenv("GIT_SHA", raising=False)
    monkeypatch.setattr(job, "run_identity",
                        lambda path: {"code_commit": "d" * 40, "dirty": True})
    with pytest.raises(job.CheckFailed, match="dirty"):
        job._code_commit(dry_run=False)
    assert job._code_commit(dry_run=True) == "d" * 40
    monkeypatch.setattr(job, "run_identity",
                        lambda path: {"code_commit": "e" * 40, "dirty": False})
    assert job._code_commit(dry_run=False) == "e" * 40


def args_for(**changes):
    return job._parser().parse_args(["--bucket", "file:///x", *changes.pop("extra", [])])


def test_default_deps_for_a_local_bucket(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_SHA", "f" * 40)
    store = LocalStorage(tmp_path)
    deps = job._default_deps(f"file://{tmp_path}", store, args_for(extra=["--workers", "2"]))
    assert deps.saved_at is job.local_saved_at
    assert deps.code_commit == "f" * 40 and deps.workers == 2
    assert deps.fit is job.station_methods.forecast_stations
    now = deps.now()
    assert now.tzinfo is not None and abs(now - datetime.now(UTC)) < timedelta(minutes=1)


def test_default_deps_for_a_gcs_bucket(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_SHA", "f" * 40)
    asked = []
    monkeypatch.setattr(job, "gcs_saved_at", lambda name: asked.append(name) or "saved")
    deps = job._default_deps("gs://my-bucket/", LocalStorage(tmp_path), args_for())
    assert asked == ["my-bucket"] and deps.saved_at == "saved"


def test_default_deps_for_the_late_check_needs_no_commit(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_SHA", "not a sha")
    deps = job._default_deps(f"file://{tmp_path}", LocalStorage(tmp_path),
                             args_for(extra=["--check-late"]))
    assert deps.code_commit == ""


def test_local_saved_at_is_the_exact_objects_time(tmp_path):
    store = LocalStorage(tmp_path)
    store.write_bytes("raw/a.csv", b"1", if_generation_match=0)
    store.write_bytes("raw/a.csv.bak", b"2", if_generation_match=0)
    [obj] = [o for o in store.list("raw/") if o.name == "raw/a.csv"]
    assert job.local_saved_at(store, "raw/a.csv") == obj.updated
    with pytest.raises(FileNotFoundError):
        job.local_saved_at(store, "raw/a")


def test_a_dry_run_with_an_unknown_official_forecast_exits_1(after_base, caplog):
    """L+2's official folder is damaged: a dry run skips that month with an ERROR line,
    still checks the rest, and exits 1 (R69)."""
    january = official(after_base.loaded(), "2027-01")
    after_base.inner.write_bytes(forecast_folder(january.manifest) + "thresholds.json",
                                 b"{}", if_generation_match=None)
    before = after_base.snapshot()
    caplog.set_level(logging.INFO)
    assert after_base.run(at(2026, 12, 11), dry_run=True) == 1
    assert after_base.snapshot() == before
    unknown = [line for line in json_lines(caplog) if line.get("event") == "official_unknown"]
    assert [line["month"] for line in unknown] == ["2027-01"]


# --- Round 2 (rulings R74, R75, R77) --------------------------------------------------


def test_a_completed_score_records_the_next_months_file(timeline):
    """R74: December's last day is completed by January's file, so the completed score
    names it; the first score, with the last day open, has no next file."""
    first, completed = timeline.scores("2026-12")
    assert "next_raw_sha256" not in first["data"]
    assert completed["data"]["raw_sha256"] == sha(raw_bytes("2026_12"))
    assert completed["data"]["next_raw_sha256"] == sha(raw_bytes("2027_01"))


def test_a_score_whose_next_month_is_in_the_same_file_names_that_file(revised):
    for score in revised.scores("2027-01"):
        assert score["data"]["last_day_complete"] is True
        assert score["data"]["next_raw_sha256"] == score["data"]["raw_sha256"]


def weekday_rows(day, level):
    return pd.DataFrame({"service_date": pd.to_datetime([day] * len(STATIONS)),
                         "station": list(STATIONS), "riders": level / len(STATIONS)})


RECENT = {"weekday": 1000.0, "saturday": 600.0, "sunday_holiday": 400.0}


@pytest.mark.parametrize("day", [
    date(2026, 11, 27),          # the day after Thanksgiving
    date(2026, 12, 24), date(2026, 12, 28), date(2026, 12, 31),
    date(2027, 1, 18),           # Martin Luther King Jr. Day: a federal holiday
    date(2027, 12, 24),          # Christmas falls on a Saturday: observed on Friday
])
def test_a_low_day_may_be_a_quarter_of_its_day_type(day):
    """R75: these days may be as low as 0.25 times their day type; the top stays 1.5."""
    kind = job.day_type(day, config())
    job._check_rows(weekday_rows(day, 0.3 * RECENT[kind]), (day,), RECENT, config(), "t")
    with pytest.raises(job.CheckFailed, match="0.25 to 1.5"):
        job._check_rows(weekday_rows(day, 0.2 * RECENT[kind]), (day,), RECENT, config(), "t")
    with pytest.raises(job.CheckFailed, match="1.6"):
        job._check_rows(weekday_rows(day, 1.6 * RECENT[kind]), (day,), RECENT, config(), "t")


@pytest.mark.parametrize("day", [date(2026, 11, 20), date(2026, 12, 4),
                                 date(2026, 12, 23), date(2027, 1, 4), date(2027, 1, 19)])
def test_an_ordinary_day_at_0_3_of_its_day_type_fails(day):
    kind = job.day_type(day, config())
    with pytest.raises(job.CheckFailed, match="0.5 to 1.5"):
        job._check_rows(weekday_rows(day, 0.3 * RECENT[kind]), (day,), RECENT, config(), "t")


def test_a_low_forecast_on_a_federal_holiday_doesnt_block_the_month(fresh):
    """End to end: January's forecast for Martin Luther King Jr. Day at 0.3 times."""
    def low_holiday(rows):
        low = pd.DatetimeIndex(rows["service_date"]) == pd.Timestamp("2027-01-18")
        return rows.assign(riders=np.where(low, rows["riders"] * 0.3, rows["riders"]))

    fresh.fit_hook = low_holiday
    assert fresh.run(at(2026, 12, 8)) == 0
    assert official(fresh.loaded(), "2027-01") is not None


def test_code_commit_strips_whitespace_around_git_sha(monkeypatch):
    monkeypatch.setenv("GIT_SHA", " " + "b" * 40 + "\n")
    assert job._code_commit(dry_run=False) == "b" * 40


@pytest.mark.parametrize("ahead, code", [(timedelta(minutes=5, seconds=1), 1),
                                         (timedelta(minutes=4), 3)])
def test_a_lock_from_the_future_is_unreadable(fresh, caplog, ahead, code):
    """R77: more than 5 minutes ahead of the clock, a lock can never age out, so it is
    treated as unreadable (exit 1, for a person) rather than held (exit 3)."""
    fresh.inner.write_bytes(job.LOCK, lock_body(at(2026, 12, 8) + ahead),
                            if_generation_match=0)
    before = fresh.snapshot()
    caplog.set_level(logging.INFO)
    assert fresh.run(at(2026, 12, 8)) == code
    assert fresh.snapshot() == before
    [line] = [line for line in json_lines(caplog) if line.get("event") == "job_failed"]
    assert line["exit_code"] == code
    if code == 1:
        assert "future" in line["error"] and job.LOCK in line["error"]


# --- A forecast that can't be scored (final review I1, ruling R78) ----------------------


@pytest.mark.parametrize("error", [
    "NoPath",               # the old network has no path for a trip in the actuals
    "UnassignedRiders",     # riders lost while assigning the actuals to its sections
])
def test_a_forecast_that_cant_be_scored_with_its_own_network_doesnt_block_the_run(
        tmp_path, monkeypatch, caplog, error):
    """December's refreshed forecast was saved with NET_A. Reconstructing the actuals
    with NET_A fails, so that forecast is skipped with one ERROR line; the run, which
    uses NET_B, still saves and serves February, and exits 1 so someone looks."""
    from crowding.network import NoPath
    raised = {"NoPath": NoPath, "UnassignedRiders": sections_module.UnassignedRiders}[error]
    h = Harness(tmp_path)
    assert h.run(at(2026, 12, 8), upload=["2026_aug_nov"]) == 0
    [december] = h.forecasts(forecast_type="refreshed", month="2026-12")
    real = sections_module.reconstruct

    def old_network_fails(trips, network, cfg):
        if network.sha256 == sha(NET_A):
            raise raised("made up: the old network can't carry these trips")
        return real(trips, network, cfg)

    monkeypatch.setattr(sections_module, "reconstruct", old_network_fails)
    caplog.set_level(logging.INFO)
    assert h.run(at(2027, 1, 8), upload=["2026_12"], net=NET_B) == 1
    failed = [line for line in json_lines(caplog) if line.get("event") == "score_failed"]
    assert [line["forecast_id"] for line in failed] == [december.forecast_id]
    assert error in failed[0]["error"]
    february = official(h.loaded(), "2027-02")
    assert february is not None and february.manifest["network_sha256"] == sha(NET_B)
    assert served_ids(h.current())[-1] == february.forecast_id
