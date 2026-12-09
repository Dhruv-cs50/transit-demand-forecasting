"""Saved forecasts, scores and the serving pointer (crowding/archive.py). All made up."""
import hashlib
import json
import logging
import math
import sys
import types
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from crowding.archive import (
    FORECAST_FILES,
    PT,
    SAVED_SCORE_DEPTH,
    ForecastBundle,
    LoadedForecasts,
    OfficialUnknown,
    SavedForecast,
    build_scorecard,
    check_current,
    day_started,
    forecast_folder,
    gcs_saved_at,
    live_days,
    load_forecasts,
    next_current,
    official,
    publish_scorecard,
    publish_serving,
    read_file,
    save_forecast,
    save_score,
)
from crowding.contract import cutoff_for, month_days
from crowding.table import forecast_id, table_bytes
from machine_learning_files.cloud_store import GcsStorage, LocalStorage, PreconditionFailed

NETWORK_BYTES = Path("tests/fixtures/crowding/gtfs_small_network.json").read_bytes()
UTC = timezone.utc
COMMIT = "0" * 40


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def iso(days):
    return [d.isoformat() for d in days]


def network_with(**changes) -> bytes:
    doc = json.loads(NETWORK_BYTES)
    doc.update(changes)
    return json.dumps(doc).encode()


def make_table(*, created, days, cutoff, forecast_type="month_ahead", method="stations",
               network_sha=sha(NETWORK_BYTES)):
    table = {
        "version": 1, "forecast_type": forecast_type, "method": method,
        "data_through": cutoff.isoformat(), "created_at": created,
        "network_sha256": network_sha, "stations": {"12": "12th St", "OA": "Oakland"},
        "sections": ["12>OA", "OA>12"],
        "day_types": {d.isoformat(): "weekday" for d in days},
        "days": {}, "direct": {},
    }
    table["forecast_id"] = forecast_id(table)
    return table


def make_bundle(*, month="2027-01", created="2026-12-08T12:00:00Z", kind="forecast",
                forecast_type="month_ahead", days=None, cutoff=None, corrects=None,
                reason=None, network=NETWORK_BYTES, cuts=None, tag=b""):
    days = month_days(month) if days is None else days
    cutoff = cutoff_for(month) if cutoff is None else cutoff
    table = make_table(created=created, days=days, cutoff=cutoff,
                       forecast_type=forecast_type, network_sha=sha(network))
    files = {
        "method_stations.parquet": b"method stations" + tag,
        "method_sections.parquet": b"method sections" + tag,
        "baseline_stations.parquet": b"baseline stations" + tag,
        "baseline_sections.parquet": b"baseline sections" + tag,
        "thresholds.json": json.dumps(
            cuts if cuts is not None else {"12>OA": [1.0, 2.0], "OA>12": [3.0, 4.0]}).encode(),
        "table.json": table_bytes(table),
        "network.json": network,
    }
    net = json.loads(network)
    manifest = {
        "version": 1, "forecast_id": table["forecast_id"], "kind": kind,
        "forecast_type": forecast_type, "month": month, "cutoff": cutoff.isoformat(),
        "created_at": created, "target_dates": iso(days), "method": "stations",
        "method_settings": {"station_spec": "made up"}, "code_commit": COMMIT,
        "input_hashes": {"2026-11": "a" * 64},
        "gtfs": {k: net[k] for k in ("feed_sha256", "published_on", "valid_from", "valid_to")},
        "network_sha256": sha(network),
        "files": {name: sha(data) for name, data in files.items()},
        "corrects": corrects, "reason": reason,
    }
    return ForecastBundle(manifest=manifest, files=files)


def rehash(bundle, files):
    """The bundle with `files` replaced and the manifest's file hashes made to match."""
    merged = {**bundle.files, **files}
    manifest = {**bundle.manifest, "files": {n: sha(d) for n, d in merged.items()}}
    return ForecastBundle(manifest=manifest, files=merged)


BUNDLE = make_bundle()
CHANGED_FILES = {**BUNDLE.files, "method_stations.parquet": b"something else"}


@pytest.fixture
def store(tmp_path):
    return LocalStorage(tmp_path / "bucket")


def snapshot(store):
    """Every object with its bytes and generation: a rewrite of identical bytes still shows."""
    return {o.name: (store.read_bytes(o.name), o.generation) for o in store.list()}


class Clock:
    """A SavedAt for tests: a save time per folder, or per object name."""

    def __init__(self, default=datetime(2026, 12, 8, 12, 0, tzinfo=UTC)):
        self.default, self.times, self.calls = default, {}, []

    def __call__(self, store, name):
        self.calls.append(name)
        for prefix, when in sorted(self.times.items(), key=lambda kv: -len(kv[0])):
            if name.startswith(prefix):
                return when
        return self.default


def saved(bundle, when=datetime(2026, 12, 8, 12, 0, tzinfo=UTC)):
    return SavedForecast(forecast_id=bundle.manifest["forecast_id"],
                         manifest=bundle.manifest, saved_at=when)


# --- save_forecast -------------------------------------------------------------------


def test_saved_forecast_cannot_be_overwritten(store):
    save_forecast(store, BUNDLE)
    before = snapshot(store)
    with pytest.raises(PreconditionFailed):
        save_forecast(store, replace(BUNDLE, files=CHANGED_FILES))   # same forecast_id
    assert snapshot(store) == before
    with pytest.raises(PreconditionFailed):
        save_forecast(store, BUNDLE)                                  # identical again
    assert snapshot(store) == before


def test_save_returns_the_id_and_uses_the_bucket_layout(store):
    assert save_forecast(store, BUNDLE) == BUNDLE.manifest["forecast_id"]
    folder = f"forecasts/month_ahead/2027-01/{BUNDLE.manifest['forecast_id']}/"
    assert forecast_folder(BUNDLE.manifest) == folder
    names = {o.name for o in store.list()}
    assert names == {folder + n for n in [*FORECAST_FILES, "manifest.sha256", "manifest.json"]}
    for name, data in BUNDLE.files.items():
        assert store.read_bytes(folder + name)[0] == data
    manifest_bytes = store.read_bytes(folder + "manifest.json")[0]
    assert json.loads(manifest_bytes) == BUNDLE.manifest
    assert store.read_bytes(folder + "manifest.sha256")[0] == (
        f"{sha(manifest_bytes)}  manifest.json\n".encode())


def test_backtests_have_their_own_folder(store):
    bundle = make_bundle(kind="backtest")
    save_forecast(store, bundle)
    folder = f"backtests/2027-01/{bundle.manifest['forecast_id']}/"
    assert forecast_folder(bundle.manifest) == folder
    assert {o.name for o in store.list()} >= {folder + "manifest.json"}


def test_refreshed_forecasts_have_their_own_folder(store):
    days = month_days("2026-12")[8:]
    bundle = make_bundle(month="2026-12", forecast_type="refreshed", days=days,
                         cutoff=date(2026, 11, 30))
    save_forecast(store, bundle)
    assert store.read_bytes(
        f"forecasts/refreshed/2026-12/{bundle.manifest['forecast_id']}/manifest.json")


class Recording:
    """A store that records every write and its precondition."""

    def __init__(self, inner):
        self.inner, self.writes = inner, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def write_bytes(self, name, data, *, if_generation_match):
        self.writes.append((name, if_generation_match))
        return self.inner.write_bytes(name, data, if_generation_match=if_generation_match)


def test_every_file_is_create_only_and_the_manifest_comes_last(store):
    recording = Recording(store)
    save_forecast(recording, BUNDLE)
    names = [name.rsplit("/", 1)[1] for name, _ in recording.writes]
    assert names[-2:] == ["manifest.sha256", "manifest.json"]
    assert sorted(names[:-2]) == sorted(FORECAST_FILES)
    assert all(g == 0 for _, g in recording.writes)


def test_an_id_already_used_anywhere_is_refused(store):
    save_forecast(store, BUNDLE)
    before = snapshot(store)
    as_backtest = ForecastBundle(manifest={**BUNDLE.manifest, "kind": "backtest"},
                                 files=BUNDLE.files)
    with pytest.raises(PreconditionFailed):
        save_forecast(store, as_backtest)
    assert snapshot(store) == before


def test_a_partial_folder_blocks_its_id(store):
    folder = forecast_folder(BUNDLE.manifest)
    store.write_bytes(folder + "table.json", BUNDLE.files["table.json"], if_generation_match=0)
    before = snapshot(store)
    with pytest.raises(PreconditionFailed):
        save_forecast(store, BUNDLE)
    assert snapshot(store) == before


def _bad_bundles():
    other_net = network_with(feed_sha256="OTHER")
    good = BUNDLE
    m = good.manifest
    yield "file hash", ForecastBundle(
        manifest={**m, "files": {**m["files"], "method_stations.parquet": "0" * 64}},
        files=good.files)
    yield "missing file", ForecastBundle(
        manifest={**m, "files": {k: v for k, v in m["files"].items() if k != "network.json"}},
        files={k: v for k, v in good.files.items() if k != "network.json"})
    yield "extra file", rehash(good, {"notes.txt": b"x"})
    tampered = json.loads(good.files["table.json"])
    tampered["method"] = "baseline"
    yield "table id", rehash(good, {"table.json": table_bytes(tampered)})
    pretty = json.dumps(json.loads(good.files["table.json"]), indent=1).encode()
    yield "table bytes", rehash(good, {"table.json": pretty})
    yield "network hash", ForecastBundle(manifest={**m, "network_sha256": "1" * 64},
                                         files=good.files)
    yield "network file", rehash(good, {"network.json": other_net})
    yield "gtfs fields", ForecastBundle(
        manifest={**m, "gtfs": {**m["gtfs"], "valid_to": "2027-12-31"}}, files=good.files)
    yield "thresholds", make_bundle(cuts={"12>OA": [3.0, 1.0], "OA>12": [3.0, 4.0]})
    yield "thresholds missing", make_bundle(cuts={"12>OA": [1.0, 2.0]})
    yield "correction without reason", make_bundle(corrects="20261201T000000Z-0badc0de")
    yield "reason without correction", make_bundle(reason="a bug")
    yield "missing key", ForecastBundle(
        manifest={k: v for k, v in m.items() if k != "code_commit"}, files=good.files)
    yield "extra key", ForecastBundle(manifest={**m, "note": "x"}, files=good.files)
    yield "date outside month", ForecastBundle(
        manifest={**m, "target_dates": [*m["target_dates"], "2027-02-01"]}, files=good.files)
    yield "target dates differ from table", ForecastBundle(
        manifest={**m, "target_dates": m["target_dates"][:-1]}, files=good.files)
    yield "cutoff differs from table", ForecastBundle(
        manifest={**m, "cutoff": "2026-11-29"}, files=good.files)
    yield "type differs from table", ForecastBundle(
        manifest={**m, "forecast_type": "refreshed"}, files=good.files)
    yield "id", ForecastBundle(manifest={**m, "forecast_id": "nope"}, files=good.files)
    yield "unknown kind", ForecastBundle(manifest={**m, "kind": "live"}, files=good.files)


@pytest.mark.parametrize("name,bundle", list(_bad_bundles()), ids=[n for n, _ in _bad_bundles()])
def test_a_bad_bundle_writes_nothing(store, name, bundle):
    with pytest.raises(ValueError):
        save_forecast(store, bundle)
    assert store.list() == []


def test_a_correction_must_name_a_saved_month_ahead_forecast(store):
    unknown = make_bundle(created="2026-12-20T12:00:00Z",
                          corrects="20261201T000000Z-0badc0de", reason="a bug")
    with pytest.raises(ValueError):
        save_forecast(store, unknown)
    assert store.list() == []
    save_forecast(store, BUNDLE)
    fix = make_bundle(created="2026-12-20T12:00:00Z",
                      corrects=BUNDLE.manifest["forecast_id"], reason="a bug")
    save_forecast(store, fix)
    refreshed_fix = make_bundle(created="2026-12-21T12:00:00Z", forecast_type="refreshed",
                                corrects=BUNDLE.manifest["forecast_id"], reason="a bug")
    with pytest.raises(ValueError):
        save_forecast(store, refreshed_fix)


def test_an_unknown_publication_date_is_recorded_not_refused(store):
    bundle = make_bundle(network=network_with(published_on=None))
    save_forecast(store, bundle)
    assert bundle.manifest["gtfs"]["published_on"] is None


# --- load_forecasts --------------------------------------------------------------------


def skipped_lines(caplog):
    found = [json.loads(r.getMessage()) for r in caplog.records
             if r.name == "crowding.archive"]
    return [line for line in found if line["event"] == "forecast_skipped"]


def test_load_returns_saved_forecasts_with_the_latest_save_time(store):
    save_forecast(store, BUNDLE)
    clock = Clock()
    folder = forecast_folder(BUNDLE.manifest)
    clock.times[folder] = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    clock.times[folder + "manifest.json"] = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)
    [found] = load_forecasts(store, clock)
    assert found.forecast_id == BUNDLE.manifest["forecast_id"]
    assert found.manifest == BUNDLE.manifest
    assert found.saved_at == datetime(2026, 12, 8, 12, 5, tzinfo=UTC)
    assert set(clock.calls) == {o.name for o in store.list()}


def test_incomplete_folder_never_loaded(store, caplog):
    save_forecast(store, BUNDLE)
    store.delete(forecast_folder(BUNDLE.manifest) + "manifest.json")
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        assert load_forecasts(store, Clock()) == []
    [line] = skipped_lines(caplog)
    assert line["event"] == "forecast_skipped" and line["reason"] == "incomplete"
    assert line["folder"] == forecast_folder(BUNDLE.manifest)


def test_hash_mismatch_folder_skipped_and_logged(store, caplog):
    save_forecast(store, BUNDLE)
    other = make_bundle(month="2027-02", created="2026-12-09T12:00:00Z")
    save_forecast(store, other)
    secret = b"ROW,12,OA,8,123"
    store.write_bytes(forecast_folder(BUNDLE.manifest) + "method_stations.parquet", secret,
                      if_generation_match=None)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        found = load_forecasts(store, Clock())
    assert [f.forecast_id for f in found] == [other.manifest["forecast_id"]]
    [line] = skipped_lines(caplog)
    assert line["reason"] == "file_hash"
    assert "ROW" not in caplog.text


def test_tampered_manifest_skipped(store, caplog):
    save_forecast(store, BUNDLE)
    name = forecast_folder(BUNDLE.manifest) + "manifest.json"
    doc = json.loads(store.read_bytes(name)[0])
    doc["method"] = "baseline"
    store.write_bytes(name, json.dumps(doc).encode(), if_generation_match=None)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        assert load_forecasts(store, Clock()) == []
    assert skipped_lines(caplog)[0]["reason"] == "manifest_hash"


def test_an_extra_object_in_a_folder_skips_it(store, caplog):
    save_forecast(store, BUNDLE)
    store.write_bytes(forecast_folder(BUNDLE.manifest) + "extra.txt", b"x",
                      if_generation_match=0)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        assert load_forecasts(store, Clock()) == []
    assert skipped_lines(caplog)[0]["reason"] == "unexpected_files"


def test_an_id_found_in_two_folders_is_skipped_in_both(store, caplog):
    save_forecast(store, BUNDLE)
    folder = forecast_folder(BUNDLE.manifest)
    copy = f"backtests/2027-01/{BUNDLE.manifest['forecast_id']}/"
    for o in store.list(folder):
        store.write_bytes(copy + o.name[len(folder):], store.read_bytes(o.name)[0],
                          if_generation_match=0)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        assert load_forecasts(store, Clock()) == []
    assert {line["reason"] for line in skipped_lines(caplog)} == {"duplicate_id"}
    assert len(skipped_lines(caplog)) == 2


def write_folder(store, bundle):
    """Write a folder by hand, consistent hashes and all, skipping save_forecast's checks
    (as an older code version, or another writer, could have)."""
    folder = forecast_folder(bundle.manifest)
    for name, data in bundle.files.items():
        store.write_bytes(folder + name, data, if_generation_match=0)
    manifest_bytes = (json.dumps(bundle.manifest, sort_keys=True, indent=2) + "\n").encode()
    store.write_bytes(folder + "manifest.sha256",
                      f"{sha(manifest_bytes)}  manifest.json\n".encode(), if_generation_match=0)
    store.write_bytes(folder + "manifest.json", manifest_bytes, if_generation_match=0)
    return folder


def list_section_bundle():
    """A bundle whose table has a list where a section name belongs."""
    table = make_table(created="2026-12-08T12:00:00Z", days=month_days("2027-01"),
                       cutoff=cutoff_for("2027-01"))
    del table["forecast_id"]
    table["sections"] = [["x"], "OA>12"]
    table["forecast_id"] = forecast_id(table)
    bundle = rehash(BUNDLE, {"table.json": table_bytes(table)})
    return ForecastBundle({**bundle.manifest, "forecast_id": table["forecast_id"]}, bundle.files)


def test_save_forecast_raises_value_error_for_any_bad_shape(store):
    with pytest.raises(ValueError):
        save_forecast(store, list_section_bundle())
    with pytest.raises(ValueError):
        save_forecast(store, ForecastBundle({**BUNDLE.manifest, "target_dates": [["x"]]},
                                            BUNDLE.files))
    assert store.list() == []


def test_a_folder_that_breaks_a_check_in_an_unexpected_way_is_skipped(store, caplog):
    bad = write_folder(store, list_section_bundle())
    other = make_bundle(month="2027-02", created="2026-12-09T12:00:00Z")
    save_forecast(store, other)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        loaded = load_forecasts(store, Clock())
    assert [f.forecast_id for f in loaded] == [other.manifest["forecast_id"]]
    [line] = skipped_lines(caplog)
    assert line["folder"] == bad and line["reason"] == "invalid"
    assert [(s.folder, s.reason) for s in loaded.skipped] == [(bad, "invalid")]


def test_a_deeply_nested_manifest_is_skipped(store, caplog):
    save_forecast(store, BUNDLE)
    folder = forecast_folder(BUNDLE.manifest)
    deep = b'{"x":' + b"[" * 200_000 + b"]" * 200_000 + b"}"
    store.write_bytes(folder + "manifest.json", deep, if_generation_match=None)
    store.write_bytes(folder + "manifest.sha256", f"{sha(deep)}  manifest.json\n".encode(),
                      if_generation_match=None)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        assert load_forecasts(store, Clock()) == []
    [line] = skipped_lines(caplog)
    assert line["reason"] == "bad_manifest" and "RecursionError" in line["detail"]


def test_load_lists_the_folders_it_skipped(store):
    save_forecast(store, BUNDLE)
    store.delete(forecast_folder(BUNDLE.manifest) + "manifest.json")
    loaded = load_forecasts(store, Clock())
    assert isinstance(loaded, LoadedForecasts) and loaded == []
    [skip] = loaded.skipped
    assert (skip.folder, skip.reason, skip.complete) == (
        forecast_folder(BUNDLE.manifest), "incomplete", False)


def test_a_stray_object_does_not_hide_the_real_folder(store, caplog):
    save_forecast(store, BUNDLE)
    fid = BUNDLE.manifest["forecast_id"]
    store.write_bytes(f"backtests/2027-01/{fid}", b"x", if_generation_match=0)
    store.write_bytes(f"forecasts/month_ahead/2027-01/{fid}x", b"x", if_generation_match=0)
    with caplog.at_level(logging.WARNING, logger="crowding.archive"):
        loaded = load_forecasts(store, Clock())
    assert [f.forecast_id for f in loaded] == [fid]
    assert {(s.folder, s.reason, s.complete) for s in loaded.skipped} == {
        (f"backtests/2027-01/{fid}", "stray_object", False),
        (f"forecasts/month_ahead/2027-01/{fid}x", "stray_object", False)}
    assert {line["reason"] for line in skipped_lines(caplog)} == {"stray_object"}
    assert official(loaded, "2027-01").forecast_id == fid


def test_read_file_checks_the_hash(store):
    save_forecast(store, BUNDLE)
    [found] = load_forecasts(store, Clock())
    assert read_file(store, found, "network.json") == NETWORK_BYTES
    store.write_bytes(forecast_folder(BUNDLE.manifest) + "network.json", b"{}",
                      if_generation_match=None)
    with pytest.raises(ValueError):
        read_file(store, found, "network.json")


# --- live days -------------------------------------------------------------------------


def test_day_counts_as_live_only_before_three_am():
    f = saved(make_bundle(days=[date(2027, 1, 1), date(2027, 1, 2)]))
    assert live_days(f, datetime(2027, 1, 1, 2, 59, tzinfo=PT)) == [date(2027, 1, 1),
                                                                   date(2027, 1, 2)]
    assert live_days(f, datetime(2027, 1, 1, 3, 0, tzinfo=PT)) == [date(2027, 1, 2)]


def test_three_am_follows_daylight_saving_time():
    spring, fall = date(2027, 3, 14), date(2027, 11, 7)
    # 03:00 PDT on 2027-03-14 is 10:00 UTC; a fixed -08:00 would say 11:00.
    assert not day_started(spring, datetime(2027, 3, 14, 9, 59, tzinfo=UTC))
    assert day_started(spring, datetime(2027, 3, 14, 10, 30, tzinfo=UTC))
    # 03:00 PST on 2027-11-07 is 11:00 UTC; a fixed -07:00 would say 10:00.
    assert not day_started(fall, datetime(2027, 11, 7, 10, 30, tzinfo=UTC))
    assert day_started(fall, datetime(2027, 11, 7, 11, 0, tzinfo=UTC))
    march = saved(make_bundle(month="2027-03", created="2027-01-05T12:00:00Z",
                              days=[spring, spring + timedelta(days=1)]))
    assert live_days(march, datetime(2027, 3, 14, 10, 30, tzinfo=UTC)) == [date(2027, 3, 15)]


def test_day_started_gives_one_answer_per_instant():
    tokyo = ZoneInfo("Asia/Tokyo")
    for instant in (datetime(2027, 3, 14, 10, 30, tzinfo=UTC),   # 03:30 PDT: begun
                    datetime(2027, 3, 14, 9, 30, tzinfo=UTC),    # 01:30 PST: not yet
                    datetime(2027, 11, 7, 9, 30, tzinfo=UTC),    # 01:30 PDT, first pass
                    datetime(2027, 11, 7, 10, 30, tzinfo=UTC),   # 02:30 PST: not yet
                    datetime(2027, 11, 7, 11, 0, tzinfo=UTC)):   # 03:00 PST: begun
        day = instant.date()
        forms = [instant, instant.astimezone(PT), instant.astimezone(tokyo),
                 instant.astimezone(timezone(timedelta(hours=-5)))]
        assert len({day_started(day, at) for at in forms}) == 1, instant
    # 02:30 on the spring-forward day doesn't exist on a Pacific clock; Python reads it
    # as 02:30 PST, which is 10:30 UTC, after 03:00 PDT.
    assert day_started(date(2027, 3, 14), datetime(2027, 3, 14, 2, 30, tzinfo=PT))
    assert day_started(date(2027, 3, 14), datetime(2027, 3, 14, 10, 30, tzinfo=UTC))


def test_a_naive_save_time_is_refused():
    with pytest.raises(ValueError):
        live_days(saved(BUNDLE), datetime(2027, 1, 1, 2, 0))
    with pytest.raises(ValueError):
        day_started(date(2027, 1, 1), datetime(2027, 1, 1, 2, 0))


def test_backtests_are_never_live():
    f = saved(make_bundle(kind="backtest"))
    assert live_days(f, datetime(2026, 12, 1, tzinfo=UTC)) == []


# --- official --------------------------------------------------------------------------


ORIGINAL = saved(BUNDLE, datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
BETTER_CORRECTION = saved(
    make_bundle(created="2026-12-20T12:00:00Z", corrects=BUNDLE.manifest["forecast_id"],
                reason="a bug"),
    datetime(2026, 12, 20, 12, 0, tzinfo=UTC))


def test_correction_never_becomes_official():
    assert official([ORIGINAL, BETTER_CORRECTION], "2027-01").forecast_id == ORIGINAL.forecast_id
    assert official([BETTER_CORRECTION], "2027-01") is None


def test_the_first_saved_month_ahead_forecast_is_official():
    later = saved(make_bundle(created="2026-12-01T12:00:00Z"),
                  datetime(2026, 12, 9, tzinfo=UTC))   # made earlier, saved later
    assert official([later, ORIGINAL], "2027-01").forecast_id == ORIGINAL.forecast_id


def test_backtests_refreshed_partial_and_other_months_are_never_official():
    backtest = saved(make_bundle(kind="backtest"), datetime(2026, 12, 1, tzinfo=UTC))
    refreshed = saved(make_bundle(forecast_type="refreshed", created="2026-12-02T00:00:00Z"),
                      datetime(2026, 12, 2, tzinfo=UTC))
    partial = saved(make_bundle(days=month_days("2027-01")[1:], created="2026-12-03T00:00:00Z"),
                    datetime(2026, 12, 3, tzinfo=UTC))
    february = saved(make_bundle(month="2027-02", created="2026-12-04T00:00:00Z"),
                     datetime(2026, 12, 4, tzinfo=UTC))
    assert official([backtest, refreshed, partial, february], "2027-01") is None
    assert official([backtest, refreshed, partial, february, ORIGINAL],
                    "2027-01").forecast_id == ORIGINAL.forecast_id


SECOND = make_bundle(created="2026-12-08T13:00:00Z", tag=b" second")


def two_month_ahead_forecasts(store):
    """The official January forecast and a second, later one for the same month."""
    save_forecast(store, BUNDLE)
    save_forecast(store, SECOND)
    clock = Clock()
    clock.times[forecast_folder(SECOND.manifest)] = datetime(2026, 12, 8, 13, tzinfo=UTC)
    assert official(load_forecasts(store, clock), "2027-01").forecast_id == ORIGINAL.forecast_id
    return clock


def file_changed(store):
    store.write_bytes(forecast_folder(BUNDLE.manifest) + "method_stations.parquet", b"x",
                      if_generation_match=None)


def file_deleted(store):
    store.delete(forecast_folder(BUNDLE.manifest) + "baseline_sections.parquet")


def sha_deleted(store):
    store.delete(forecast_folder(BUNDLE.manifest) + "manifest.sha256")


def id_copied(store):
    folder = forecast_folder(BUNDLE.manifest)
    copy = f"backtests/2027-01/{BUNDLE.manifest['forecast_id']}/"
    for o in store.list(folder):
        store.write_bytes(copy + o.name[len(folder):], store.read_bytes(o.name)[0],
                          if_generation_match=0)


def extra_object(store):
    store.write_bytes(forecast_folder(BUNDLE.manifest) + "notes.txt", b"x",
                      if_generation_match=0)


@pytest.mark.parametrize("damage", [file_changed, file_deleted, sha_deleted, id_copied,
                                    extra_object])
def test_official_is_unknown_while_a_complete_month_ahead_folder_fails(store, damage):
    clock = two_month_ahead_forecasts(store)
    damage(store)
    loaded = load_forecasts(store, clock)
    assert SECOND.manifest["forecast_id"] in [f.forecast_id for f in loaded]
    with pytest.raises(OfficialUnknown):
        official(loaded, "2027-01")
    with pytest.raises(ValueError):          # OfficialUnknown is a ValueError
        official(loaded, "2027-01")
    assert official(loaded, "2027-02") is None


def test_a_crashed_save_does_not_block_the_official_choice(store):
    clock = two_month_ahead_forecasts(store)
    store.delete(forecast_folder(BUNDLE.manifest) + "manifest.json")   # never finished
    loaded = load_forecasts(store, clock)
    assert official(loaded, "2027-01").forecast_id == SECOND.manifest["forecast_id"]


def test_a_failing_backtest_or_refreshed_folder_does_not_block_the_official_choice(store):
    save_forecast(store, BUNDLE)
    backtest = make_bundle(kind="backtest", created="2026-12-08T14:00:00Z")
    refreshed = make_bundle(forecast_type="refreshed", created="2026-12-08T15:00:00Z")
    for bundle in (backtest, refreshed):
        save_forecast(store, bundle)
        store.write_bytes(forecast_folder(bundle.manifest) + "network.json", b"{}",
                          if_generation_match=None)
    loaded = load_forecasts(store, Clock())
    assert len(loaded.skipped) == 2
    assert official(loaded, "2027-01").forecast_id == ORIGINAL.forecast_id


def test_scorecard_marks_the_official_unknown_for_a_month_with_a_failing_folder(store):
    clock = two_month_ahead_forecasts(store)
    file_changed(store)
    feb = make_bundle(month="2027-02", created="2026-12-09T12:00:00Z")
    save_forecast(store, feb)
    card = build_scorecard(store, forecasts=load_forecasts(store, clock))
    assert [e["official"] for e in card["months"]["2027-01"]] == [None]
    assert [e["official"] for e in card["months"]["2027-02"]] == [True]


# --- scores ----------------------------------------------------------------------------

DEC = make_bundle(month="2026-12", created="2026-11-05T12:00:00Z")
DEC_ID = DEC.manifest["forecast_id"]
DEC_DAYS = month_days("2026-12")
DEC_F = saved(DEC, datetime(2026, 11, 5, 13, 0, tzinfo=UTC))   # before December: all live


def score(*, content="c1", body="b1", complete=False, days=None, live=None, backtest=None,
          forecast=DEC_ID, month="2026-12", network=sha(NETWORK_BYTES),
          scored_at="2027-01-07T12:00:00Z", metrics=None, extra_data=None):
    days = (DEC_DAYS if complete else DEC_DAYS[:-1]) if days is None else days
    metrics = metrics if metrics is not None else {"section": {"wape_pct": 21.5}}
    if live is None and backtest is None:
        live = days
    row = lambda ds: None if not ds else {"days": iso(ds), "metrics": metrics}  # noqa: E731
    return {
        "forecast_id": forecast, "month": month,
        "data": {"raw_sha256": "f" * 64, "content_sha256": content * 32,
                 "body_sha256": body * 32, "last_day_complete": complete,
                 **(extra_data or {})},
        "network_sha256": network, "scored_at": scored_at, "days": iso(days),
        "live": row(live or []), "backtest": row(backtest or []),
    }


NEXT_RAW = "a" * 64      # the next month's raw file


@pytest.fixture
def dec_store(store):
    save_forecast(store, DEC)
    return store


def saved_scores(store, forecast=DEC_ID):
    return [json.loads(store.read_bytes(o.name)[0]) for o in store.list(f"scores/{forecast}/")]


def test_december_scores_thirty_days_then_completed_covers_thirty_one(dec_store):
    name = save_score(dec_store, DEC_F, score())
    assert name == f"scores/{DEC_ID}/{'c1' * 32}.json"
    [first] = saved_scores(dec_store)
    assert first["status"] == "original"
    assert len(first["days"]) == 30 and first["left_out"] == ["2026-12-31"]
    later = score(content="c2", complete=True, scored_at="2027-02-07T12:00:00Z")
    assert save_score(dec_store, DEC_F, later) == f"scores/{DEC_ID}/{'c2' * 32}.json"
    statuses = {s["data"]["content_sha256"]: s for s in saved_scores(dec_store)}
    completed = statuses["c2" * 32]
    assert completed["status"] == "completed"
    assert len(completed["days"]) == 31 and completed["left_out"] == []
    assert statuses["c1" * 32]["status"] == "original"


def test_the_same_hash_adds_nothing(dec_store):
    save_score(dec_store, DEC_F, score())
    before = snapshot(dec_store)
    assert save_score(dec_store, DEC_F, score(scored_at="2027-01-08T00:00:00Z")) is None
    assert snapshot(dec_store) == before


def test_any_other_change_is_revised(dec_store):
    save_score(dec_store, DEC_F, score())
    save_score(dec_store, DEC_F, score(content="c3", body="b3"))                 # body changed
    save_score(dec_store, DEC_F, score(content="c4", body="b3", complete=True))  # completes b3
    save_score(dec_store, DEC_F, score(content="c5", body="b3", complete=True))  # last day changed
    found = {s["data"]["content_sha256"][:2]: s["status"] for s in saved_scores(dec_store)}
    assert found == {"c1": "original", "c3": "revised", "c4": "completed", "c5": "revised"}


def test_a_full_month_first_score_is_original(dec_store):
    save_score(dec_store, DEC_F, score(complete=True))
    assert [s["status"] for s in saved_scores(dec_store)] == ["original"]


@pytest.mark.parametrize("change", [
    dict(days=DEC_DAYS[:-2]),                               # leaves out more than the open day
    dict(days=DEC_DAYS, complete=False),                    # scores the open day
    dict(days=DEC_DAYS[:-1], complete=True),                # leaves out a complete day
    dict(network="9" * 64),                                 # not the forecast's own network
    dict(forecast="20261105T120000Z-00000000"),             # no such forecast
    dict(month="2027-01"),                                  # not the forecast's month
    dict(live=DEC_DAYS[:10], backtest=DEC_DAYS[5:30]),      # rows overlap
    dict(live=DEC_DAYS[:10], backtest=DEC_DAYS[10:20]),     # rows miss days
    dict(metrics={"wape_pct": float("nan")}),               # not finite
    dict(metrics={"wape_pct": math.inf}),                   # not finite
    dict(metrics={"wape": "text"}),                         # text
    dict(metrics={"x": [1, {"y": None}]}),                  # a list
    dict(metrics={"wape": None}),                           # null
    dict(metrics={"wape": True}),                           # true is not a number
    dict(metrics={"a": {"b": {"c": {"d": {"e": 1.0}}}}}),   # nested too deep
    dict(metrics=["wape", 1.0]),                            # not an object
    dict(live=DEC_DAYS[:-1], backtest=None, scored_at=5),   # scored_at not text
    # R74: the next month's file, only for a complete last day, as a sha256
    dict(extra_data={"next_raw_sha256": NEXT_RAW}),          # last day still open
    dict(complete=True, extra_data={"next_raw_sha256": "F" * 64}),
    dict(complete=True, extra_data={"next_raw_sha256": "f" * 63}),
    dict(complete=True, extra_data={"next_raw_sha256": None}),
    dict(complete=True, extra_data={"next_raw_sha256": 5}),
    dict(complete=True, extra_data={"previous_raw_sha256": NEXT_RAW}),   # unknown key
])
def test_a_bad_score_is_refused(dec_store, change):
    with pytest.raises(ValueError):
        save_score(dec_store, DEC_F, score(**change))
    assert dec_store.list("scores/") == []


def test_metrics_may_be_nested_objects_of_finite_numbers(dec_store):
    metrics = {"method": {"section_wape_pct": 19.0, "bias": -0.5},
               "baseline": {"section_wape_pct": 20.0, "days": 30}}
    save_score(dec_store, DEC_F, score(metrics=metrics))
    [found] = saved_scores(dec_store)
    assert found["live"]["metrics"] == metrics


def test_a_forecast_whose_folder_fails_a_check_is_never_scored(dec_store):
    dec_store.write_bytes(forecast_folder(DEC.manifest) + "method_stations.parquet",
                          b"tampered", if_generation_match=None)
    assert load_forecasts(dec_store, Clock()) == []
    with pytest.raises(ValueError):
        save_score(dec_store, DEC_F, score())
    assert dec_store.list("scores/") == []


def test_a_forecast_missing_from_the_bucket_is_never_scored(store):
    with pytest.raises(ValueError):
        save_score(store, DEC_F, score())
    assert store.list() == []


def test_a_forecast_unlike_its_saved_folder_is_never_scored(dec_store):
    other = SavedForecast(DEC_ID, {**DEC.manifest, "code_commit": "1" * 40},
                          DEC_F.saved_at)
    with pytest.raises(ValueError):
        save_score(dec_store, other, score())
    assert dec_store.list("scores/") == []


def test_a_forecast_whose_id_is_in_two_folders_is_never_scored(dec_store):
    folder = forecast_folder(DEC.manifest)
    copy = f"backtests/2026-12/{DEC_ID}/"
    for o in dec_store.list(folder):
        dec_store.write_bytes(copy + o.name[len(folder):], dec_store.read_bytes(o.name)[0],
                              if_generation_match=0)
    with pytest.raises(ValueError):
        save_score(dec_store, DEC_F, score())
    assert dec_store.list("scores/") == []


def test_a_score_for_another_forecast_is_refused(dec_store):
    other = make_bundle(month="2026-12", created="2026-11-06T12:00:00Z")
    save_forecast(dec_store, other)
    with pytest.raises(ValueError):
        save_score(dec_store, DEC_F, score(forecast=other.manifest["forecast_id"]))
    assert dec_store.list("scores/") == []


MID_DECEMBER = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)   # 04:00 PT: Dec 1-10 had begun


@pytest.mark.parametrize("rows", [
    dict(live=DEC_DAYS[:-1]),                                  # claims begun days as live
    dict(backtest=DEC_DAYS[:-1]),                              # hides live days
    dict(live=DEC_DAYS[11:30], backtest=DEC_DAYS[:11]),        # one live day too few
    dict(live=DEC_DAYS[9:30], backtest=DEC_DAYS[:9]),          # one begun day as live
])
def test_the_live_split_must_follow_the_save_time(dec_store, rows):
    f = replace(DEC_F, saved_at=MID_DECEMBER)
    with pytest.raises(ValueError):
        save_score(dec_store, f, score(**rows))
    assert dec_store.list("scores/") == []
    save_score(dec_store, f, score(live=DEC_DAYS[10:30], backtest=DEC_DAYS[:10]))
    [found] = saved_scores(dec_store)
    assert found["live"]["days"] == iso(DEC_DAYS[10:30])


def test_the_open_last_day_is_left_out_of_the_live_row(dec_store):
    f = replace(DEC_F, saved_at=MID_DECEMBER)
    save_score(dec_store, f, score(live=DEC_DAYS[10:30], backtest=DEC_DAYS[:10]))
    save_score(dec_store, f, score(content="c2", complete=True,
                                   live=DEC_DAYS[10:], backtest=DEC_DAYS[:10]))
    found = {s["data"]["content_sha256"][:2]: s for s in saved_scores(dec_store)}
    assert found["c1"]["live"]["days"][-1] == "2026-12-30"
    assert found["c2"]["live"]["days"][-1] == "2026-12-31"
    assert found["c2"]["status"] == "completed"


def test_a_saved_score_names_the_method_and_cutoff(dec_store):
    save_score(dec_store, DEC_F, score())
    [found] = saved_scores(dec_store)
    assert found["forecast"] == {
        "kind": "forecast", "forecast_type": "month_ahead", "method": "stations",
        "cutoff": DEC.manifest["cutoff"], "corrects": None, "reason": None,
        "created_at": "2026-11-05T12:00:00Z"}


def test_a_backtest_forecast_has_no_live_row(store):
    bundle = make_bundle(month="2026-12", created="2026-11-06T12:00:00Z", kind="backtest")
    save_forecast(store, bundle)
    bid = bundle.manifest["forecast_id"]
    f = saved(bundle, datetime(2026, 11, 6, 13, 0, tzinfo=UTC))
    with pytest.raises(ValueError):
        save_score(store, f, score(forecast=bid))
    save_score(store, f, score(forecast=bid, backtest=DEC_DAYS[:-1]))
    [found] = saved_scores(store, bid)
    assert found["live"] is None and len(found["backtest"]["days"]) == 30
    assert found["forecast"]["kind"] == "backtest"


def test_live_and_backtest_rows_stay_separate(dec_store):
    save_score(dec_store, replace(DEC_F, saved_at=MID_DECEMBER),
               score(live=DEC_DAYS[10:30], backtest=DEC_DAYS[:10]))
    [found] = saved_scores(dec_store)
    assert found["live"]["days"] == iso(DEC_DAYS[10:30])
    assert found["backtest"]["days"] == iso(DEC_DAYS[:10])


# --- scorecard -------------------------------------------------------------------------


def test_scorecard_keeps_every_score_official_first(dec_store):
    fix = make_bundle(month="2026-12", created="2026-11-20T12:00:00Z", corrects=DEC_ID,
                      reason="a bug")
    save_forecast(dec_store, fix)
    fix_id = fix.manifest["forecast_id"]
    fix_f = saved(fix, datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
    save_score(dec_store, DEC_F, score(metrics={"section": {"wape_pct": 900.0}}))   # bad score
    save_score(dec_store, DEC_F,
               score(content="c2", complete=True, scored_at="2027-02-07T12:00:00Z"))
    save_score(dec_store, fix_f, score(forecast=fix_id, metrics={"section": {"wape_pct": 5.0}}))
    dec_store.write_bytes(f"scores/{DEC_ID}/{'e' * 64}.json", b"not json",
                          if_generation_match=0)
    clock = Clock()
    clock.times[forecast_folder(DEC.manifest)] = datetime(2026, 11, 5, 12, tzinfo=UTC)
    clock.times[forecast_folder(fix.manifest)] = datetime(2026, 11, 20, 12, tzinfo=UTC)
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, clock))
    entries = card["months"]["2026-12"]
    assert [e["forecast_id"] for e in entries] == [DEC_ID, fix_id]
    assert [e["official"] for e in entries] == [True, False]
    assert entries[1]["corrects"] == DEC_ID and entries[1]["reason"] == "a bug"
    assert entries[0]["method"] == "stations" and entries[0]["cutoff"] == DEC.manifest["cutoff"]
    assert [e["waiting_for_data"] for e in entries] == [False, False]
    assert [s["status"] for s in entries[0]["scores"]] == ["original", "completed"]
    assert entries[0]["scores"][0]["live"]["metrics"]["section"]["wape_pct"] == 900.0
    assert card["unreadable"] == [f"scores/{DEC_ID}/{'e' * 64}.json"]


def test_scorecard_needs_the_loaded_forecasts(dec_store):
    save_score(dec_store, DEC_F, score())
    with pytest.raises(TypeError):
        build_scorecard(dec_store)


def test_a_forecast_with_no_score_yet_is_waiting_for_data(store):
    save_forecast(store, BUNDLE)
    card = build_scorecard(store, forecasts=load_forecasts(store, Clock()))
    [entry] = card["months"]["2027-01"]
    assert entry["forecast_id"] == BUNDLE.manifest["forecast_id"]
    assert entry["waiting_for_data"] is True and entry["scores"] == []
    assert entry["official"] is True
    assert entry["method"] == "stations" and entry["cutoff"] == BUNDLE.manifest["cutoff"]


def test_scores_of_a_forecast_that_no_longer_loads_stay_visible(dec_store):
    save_score(dec_store, DEC_F, score())
    dec_store.write_bytes(forecast_folder(DEC.manifest) + "method_stations.parquet",
                          b"tampered", if_generation_match=None)
    loaded = load_forecasts(dec_store, Clock())
    card = build_scorecard(dec_store, forecasts=loaded)
    [entry] = card["months"]["2026-12"]
    assert entry["forecast_id"] == DEC_ID and len(entry["scores"]) == 1
    assert entry["official"] is None   # the month's official folder fails: unknown


def test_an_orphan_score_in_a_month_with_a_known_official_is_not_official(store):
    bundle = make_bundle(month="2026-12", created="2026-11-06T12:00:00Z", kind="backtest")
    save_forecast(store, bundle)
    save_score(store, saved(bundle), score(forecast=bundle.manifest["forecast_id"],
                                           backtest=DEC_DAYS[:-1]))
    store.write_bytes(forecast_folder(bundle.manifest) + "network.json", b"{}",
                      if_generation_match=None)
    card = build_scorecard(store, forecasts=load_forecasts(store, Clock()))
    [entry] = card["months"]["2026-12"]
    assert entry["official"] is False and entry["kind"] == "backtest"
    assert entry["method"] == "stations" and len(entry["scores"]) == 1


def nested(levels):
    """`levels` objects, one inside the next, around a number."""
    value = 1.0
    for _ in range(levels):
        value = {"k": value}
    return value


def store_raw_score(store, good, content, **changes):
    """Write a score file by hand (as a foreign writer could), bypassing save_score."""
    bad = {**good, **changes,
           "data": {**changes.get("data", good["data"]), "content_sha256": content}}
    raw = json.dumps(bad).encode()     # json.dumps writes NaN as it is
    store.write_bytes(f"scores/{DEC_ID}/{content}.json", raw, if_generation_match=0)


@pytest.mark.parametrize("bad", [
    dict(live={"days": iso(DEC_DAYS[:-1]), "metrics": {"wape": float("nan")}}),
    dict(live={"days": iso(DEC_DAYS[:-1]), "metrics": {"wape": float("inf")}}),
    # score -> live -> metrics -> nested(n): depth n + 2, one level past the cap
    dict(live={"days": iso(DEC_DAYS[:-1]), "metrics": nested(SAVED_SCORE_DEPTH - 1)}),
    dict(forecast={}),                               # an orphan's forecast block
], ids=["nan", "infinity", "past_depth_cap", "empty_forecast_block"])
def test_a_score_file_the_scorecard_can_not_publish_is_unreadable(dec_store, bad):
    save_score(dec_store, DEC_F, score())
    good = saved_scores(dec_store)[0]
    store_raw_score(dec_store, good, "e" * 64, **bad)
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, Clock()))
    assert card["unreadable"] == [f"scores/{DEC_ID}/{'e' * 64}.json"]
    publish_scorecard(dec_store, card)
    published = json.loads(dec_store.read_bytes("serving/scorecard.json")[0])
    assert [len(e["scores"]) for e in published["months"]["2026-12"]] == [1]


def test_a_score_file_at_the_depth_cap_is_published(dec_store):
    save_score(dec_store, DEC_F, score())
    good = saved_scores(dec_store)[0]
    store_raw_score(dec_store, good, "e" * 64,
                    live={"days": iso(DEC_DAYS[:-1]), "metrics": nested(SAVED_SCORE_DEPTH - 2)})
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, Clock()))
    assert card["unreadable"] == []
    publish_scorecard(dec_store, card)


def test_a_save_time_before_the_forecast_was_made_is_refused(dec_store):
    created = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)     # DEC's created_at
    with pytest.raises(ValueError):
        save_score(dec_store, replace(DEC_F, saved_at=created - timedelta(minutes=5, seconds=1)),
                   score())
    assert dec_store.list("scores/") == []
    save_score(dec_store, replace(DEC_F, saved_at=created - timedelta(minutes=5)), score())
    assert len(saved_scores(dec_store)) == 1


def test_a_score_that_can_not_be_read_is_listed_not_a_crash(dec_store):
    save_score(dec_store, DEC_F, score())
    good = saved_scores(dec_store)[0]
    for i, scored_at in enumerate([5, ["x"], "yesterday"]):
        content = f"{i + 1:064x}"
        bad = {**good, "scored_at": scored_at,
               "data": {**good["data"], "content_sha256": content}}
        dec_store.write_bytes(f"scores/{DEC_ID}/{content}.json", json.dumps(bad).encode(),
                              if_generation_match=0)
    content = "d" * 64
    dec_store.write_bytes(f"scores/{DEC_ID}/{content}.json",
                          b'{"x":' + b"[" * 200_000 + b"]" * 200_000 + b"}",
                          if_generation_match=0)
    for content in ("5" * 64, "6" * 64):
        dec_store.write_bytes(f"scores/{DEC_ID}/{content}.json", json.dumps(
            {**good, "data": {**good["data"], "content_sha256": 5}}).encode(),
            if_generation_match=0)
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, Clock()))
    [entry] = card["months"]["2026-12"]
    assert [s["data"]["content_sha256"] for s in entry["scores"]] == ["c1" * 32]
    assert len(card["unreadable"]) == 6


def test_publish_scorecard_uses_generations(store):
    publish_scorecard(store, {"version": 1, "months": {}, "unreadable": []})
    publish_scorecard(store, {"version": 1, "months": {"x": []}, "unreadable": []})
    assert json.loads(store.read_bytes("serving/scorecard.json")[0])["months"] == {"x": []}


# --- serving ---------------------------------------------------------------------------


NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def entry(id_, first, last, digest="a" * 64):
    return {"object": f"serving/tables/{id_}.json", "sha256": digest,
            "first_date": first, "last_date": last}


ID_A, ID_B = "20261201T000000Z-0000000a", "20261202T000000Z-0000000b"


def test_current_json_must_not_overlap():
    check_current({"tables": [entry(ID_A, "2027-01-01", "2027-01-31"),
                              entry(ID_B, "2027-02-01", "2027-02-28")]})
    for bad in (
        {"tables": [entry(ID_A, "2027-01-01", "2027-01-31"),
                    entry(ID_B, "2027-01-31", "2027-02-28")]},             # overlap
        {"tables": [entry(ID_B, "2027-02-01", "2027-02-28"),
                    entry(ID_A, "2027-01-01", "2027-01-31")]},             # not sorted
        {"tables": [entry(ID_A, "2027-01-31", "2027-01-01")]},             # first > last
        {"tables": [{**entry(ID_A, "2027-01-01", "2027-01-31"), "x": 1}]},
        {"tables": [entry("../x", "2027-01-01", "2027-01-31")]},
        {"tables": [entry(ID_A, "2027-01-01", "2027-01-31", digest="z")]},
        {"tables": []} | {"extra": 1},
    ):
        with pytest.raises(ValueError):
            check_current(bad)


def test_next_current_switches_to_a_correction_at_its_start():
    current = {"tables": [entry(ID_A, "2027-01-01", "2027-01-31")]}
    fix = entry(ID_B, "2027-01-01", "2027-01-31", digest="b" * 64)
    found = next_current(current, fix, start=date(2027, 1, 10))
    assert found == {"tables": [entry(ID_A, "2027-01-01", "2027-01-09"),
                                entry(ID_B, "2027-01-10", "2027-01-31", digest="b" * 64)]}
    whole = next_current(current, fix, start=date(2027, 1, 1))
    assert whole == {"tables": [entry(ID_B, "2027-01-01", "2027-01-31", digest="b" * 64)]}
    with pytest.raises(ValueError):
        next_current(current, fix, start=None)        # would overlap
    id_c = "20261203T000000Z-0000000c"
    two = {"tables": [entry(ID_A, "2027-01-01", "2027-01-31"),
                      entry(id_c, "2027-02-01", "2027-02-28")]}
    found = next_current(two, fix, start=date(2027, 1, 10))
    assert [t["object"] for t in found["tables"]] == [
        f"serving/tables/{i}.json" for i in (ID_A, ID_B, id_c)]
    assert found["tables"][2] == two["tables"][1]
    wide = entry(ID_B, "2027-01-01", "2027-01-15")
    with pytest.raises(ValueError):                   # would split January in two
        next_current(current, wide, start=date(2027, 1, 10))


@pytest.fixture
def saved_store(store):
    save_forecast(store, BUNDLE)
    return store


def loaded(store, id_):
    return next(f for f in load_forecasts(store, Clock()) if f.forecast_id == id_)


def test_publish_serving_copies_the_saved_table(saved_store):
    f = loaded(saved_store, BUNDLE.manifest["forecast_id"])
    current = publish_serving(saved_store, f, now=NOW)
    obj = f"serving/tables/{f.forecast_id}.json"
    assert saved_store.read_bytes(obj)[0] == BUNDLE.files["table.json"]
    assert current == {"tables": [{"object": obj, "sha256": sha(BUNDLE.files["table.json"]),
                                   "first_date": "2027-01-01", "last_date": "2027-01-31"}]}
    assert json.loads(saved_store.read_bytes("serving/current.json")[0]) == current
    before = snapshot(saved_store)
    assert publish_serving(saved_store, f, now=NOW) == current   # a retry changes nothing
    assert snapshot(saved_store) == before


def test_publish_serving_switches_to_a_correction(saved_store):
    original = loaded(saved_store, BUNDLE.manifest["forecast_id"])
    publish_serving(saved_store, original, now=NOW)
    bundle = make_bundle(created="2027-01-09T12:00:00Z", corrects=original.forecast_id,
                         reason="a bug")
    save_forecast(saved_store, bundle)
    fix = loaded(saved_store, bundle.manifest["forecast_id"])
    with pytest.raises(ValueError):    # 2027-01-09 began at 03:00 PT, before 12:00 UTC
        publish_serving(saved_store, fix, now=datetime(2027, 1, 9, 12, tzinfo=UTC),
                        start=date(2027, 1, 9))
    current = publish_serving(saved_store, fix, now=datetime(2027, 1, 9, 12, tzinfo=UTC),
                              start=date(2027, 1, 10))
    assert [(t["object"], t["first_date"], t["last_date"]) for t in current["tables"]] == [
        (f"serving/tables/{original.forecast_id}.json", "2027-01-01", "2027-01-09"),
        (f"serving/tables/{fix.forecast_id}.json", "2027-01-10", "2027-01-31")]


def test_only_month_ahead_forecasts_are_served(store):
    days = month_days("2026-12")[8:]
    refreshed = make_bundle(month="2026-12", forecast_type="refreshed", days=days,
                            cutoff=date(2026, 11, 30))
    backtest = make_bundle(kind="backtest")
    for bundle in (refreshed, backtest):
        save_forecast(store, bundle)
        with pytest.raises(ValueError):
            publish_serving(store, loaded(store, bundle.manifest["forecast_id"]), now=NOW)
    assert store.list("serving/") == []


def test_a_correction_needs_a_start_and_an_original_does_not_take_one(saved_store):
    original = loaded(saved_store, BUNDLE.manifest["forecast_id"])
    with pytest.raises(ValueError):
        publish_serving(saved_store, original, now=NOW, start=date(2027, 1, 10))
    bundle = make_bundle(created="2026-12-20T12:00:00Z", corrects=original.forecast_id,
                         reason="a bug")
    save_forecast(saved_store, bundle)
    with pytest.raises(ValueError):
        publish_serving(saved_store, loaded(saved_store, bundle.manifest["forecast_id"]),
                        now=NOW)
    assert saved_store.list("serving/") == []


class RacingStore(Recording):
    """Another run writes serving/current.json right after this one reads it."""

    def read_bytes(self, name):
        found = self.inner.read_bytes(name)
        if name == "serving/current.json":
            self.inner.write_bytes(name, b'{"tables":[]}\n', if_generation_match=None)
        return found


def test_a_race_on_current_json_raises_precondition_failed(saved_store):
    f = loaded(saved_store, BUNDLE.manifest["forecast_id"])
    with pytest.raises(PreconditionFailed):
        publish_serving(RacingStore(saved_store), f, now=NOW)
    assert saved_store.read_bytes("serving/current.json")[0] == b'{"tables":[]}\n'


def test_a_tampered_saved_table_is_not_served(saved_store):
    f = loaded(saved_store, BUNDLE.manifest["forecast_id"])
    saved_store.write_bytes(forecast_folder(f.manifest) + "table.json", b"{}",
                            if_generation_match=None)
    with pytest.raises(ValueError):
        publish_serving(saved_store, f, now=NOW)
    assert saved_store.list("serving/") == []


# --- gcs_saved_at ----------------------------------------------------------------------


def test_gcs_saved_at_reads_time_created(monkeypatch):
    created = datetime(2026, 12, 8, 11, 0, tzinfo=UTC)
    asked = []

    class Bucket:
        def get_blob(self, name):
            asked.append(name)
            if name == "missing":
                return None
            return types.SimpleNamespace(time_created=created,
                                         updated=created + timedelta(days=1))

    class Client:
        def bucket(self, name):
            assert name == "crowding-bucket"
            return Bucket()

    storage = types.ModuleType("google.cloud.storage")
    storage.Client = Client
    cloud = types.ModuleType("google.cloud")
    cloud.storage = storage
    google = types.ModuleType("google")
    google.cloud = cloud
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.cloud", cloud)
    monkeypatch.setitem(sys.modules, "google.cloud.storage", storage)

    saved_at = gcs_saved_at("crowding-bucket")
    store = GcsStorage("crowding-bucket")
    assert saved_at(store, "forecasts/a/manifest.json") == created
    assert asked == ["forecasts/a/manifest.json"]
    with pytest.raises(FileNotFoundError):
        saved_at(store, "missing")
    with pytest.raises(ValueError):
        saved_at(GcsStorage("another-bucket"), "x")


def test_importing_archive_does_not_import_google():
    import subprocess
    code = ("import sys, crowding.archive; "
            "sys.exit(1 if any(m.startswith('google') for m in sys.modules) else 0)")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# --- The next month's file in a completed score (ruling R74) --------------------------


def test_a_completed_score_records_the_next_months_file(dec_store):
    save_score(dec_store, DEC_F, score())
    later = score(content="c2", complete=True, scored_at="2027-02-07T12:00:00Z",
                  extra_data={"next_raw_sha256": NEXT_RAW})
    save_score(dec_store, DEC_F, later)
    found = {s["data"]["content_sha256"][:2]: s for s in saved_scores(dec_store)}
    assert found["c2"]["status"] == "completed"
    assert found["c2"]["data"]["next_raw_sha256"] == NEXT_RAW
    assert "next_raw_sha256" not in found["c1"]["data"]
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, Clock()))
    assert card["unreadable"] == []
    [entry] = card["months"]["2026-12"]
    assert sorted(s["data"].get("next_raw_sha256", "") for s in entry["scores"]) == [
        "", NEXT_RAW]


def test_a_complete_score_without_the_next_months_file_is_still_accepted(dec_store):
    """Optional: a month whose source dates are service dates needs no next file."""
    save_score(dec_store, DEC_F, score(complete=True))
    [found] = saved_scores(dec_store)
    assert set(found["data"]) == {"raw_sha256", "content_sha256", "body_sha256",
                                  "last_day_complete"}


@pytest.mark.parametrize("value", ["F" * 64, "f" * 63, None, 5])
def test_a_saved_score_with_a_bad_next_raw_sha256_is_unreadable(dec_store, value):
    save_score(dec_store, DEC_F, score())
    good = saved_scores(dec_store)[0]
    store_raw_score(dec_store, good, "e" * 64,
                    data={**good["data"], "last_day_complete": True,
                          "next_raw_sha256": value})
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, Clock()))
    assert card["unreadable"] == [f"scores/{DEC_ID}/{'e' * 64}.json"]
    with pytest.raises(ValueError, match="earlier score"):     # and blocks a new save
        save_score(dec_store, DEC_F, score(content="c9", complete=True))


def test_a_saved_score_with_a_good_next_raw_sha256_is_read(dec_store):
    save_score(dec_store, DEC_F, score())
    good = saved_scores(dec_store)[0]
    store_raw_score(dec_store, good, "e" * 64,
                    data={**good["data"], "last_day_complete": True,
                          "next_raw_sha256": NEXT_RAW})
    card = build_scorecard(dec_store, forecasts=load_forecasts(dec_store, Clock()))
    assert card["unreadable"] == []
