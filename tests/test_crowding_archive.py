"""Saved forecasts, scores and the serving pointer (crowding/archive.py). All made up."""
import hashlib
import json
import logging
import sys
import types
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from crowding.archive import (
    FORECAST_FILES,
    PT,
    ForecastBundle,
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


# --- scores ----------------------------------------------------------------------------

DEC = make_bundle(month="2026-12", created="2026-11-05T12:00:00Z")
DEC_ID = DEC.manifest["forecast_id"]
DEC_DAYS = month_days("2026-12")


def score(*, content="c1", body="b1", complete=False, days=None, live=None, backtest=None,
          forecast=DEC_ID, month="2026-12", network=sha(NETWORK_BYTES),
          scored_at="2027-01-07T12:00:00Z", metrics=None):
    days = (DEC_DAYS if complete else DEC_DAYS[:-1]) if days is None else days
    metrics = metrics if metrics is not None else {"section": {"wape_pct": 21.5}}
    if live is None and backtest is None:
        live = days
    row = lambda ds: None if not ds else {"days": iso(ds), "metrics": metrics}  # noqa: E731
    return {
        "forecast_id": forecast, "month": month,
        "data": {"raw_sha256": "f" * 64, "content_sha256": content * 32,
                 "body_sha256": body * 32, "last_day_complete": complete},
        "network_sha256": network, "scored_at": scored_at, "days": iso(days),
        "live": row(live or []), "backtest": row(backtest or []),
    }


@pytest.fixture
def dec_store(store):
    save_forecast(store, DEC)
    return store


def saved_scores(store, forecast=DEC_ID):
    return [json.loads(store.read_bytes(o.name)[0]) for o in store.list(f"scores/{forecast}/")]


def test_december_scores_thirty_days_then_completed_covers_thirty_one(dec_store):
    name = save_score(dec_store, score())
    assert name == f"scores/{DEC_ID}/{'c1' * 32}.json"
    [first] = saved_scores(dec_store)
    assert first["status"] == "original"
    assert len(first["days"]) == 30 and first["left_out"] == ["2026-12-31"]
    later = score(content="c2", complete=True, scored_at="2027-02-07T12:00:00Z")
    assert save_score(dec_store, later) == f"scores/{DEC_ID}/{'c2' * 32}.json"
    statuses = {s["data"]["content_sha256"]: s for s in saved_scores(dec_store)}
    completed = statuses["c2" * 32]
    assert completed["status"] == "completed"
    assert len(completed["days"]) == 31 and completed["left_out"] == []
    assert statuses["c1" * 32]["status"] == "original"


def test_the_same_hash_adds_nothing(dec_store):
    save_score(dec_store, score())
    before = snapshot(dec_store)
    assert save_score(dec_store, score(scored_at="2027-01-08T00:00:00Z")) is None
    assert snapshot(dec_store) == before


def test_any_other_change_is_revised(dec_store):
    save_score(dec_store, score())
    save_score(dec_store, score(content="c3", body="b3"))                 # body changed
    save_score(dec_store, score(content="c4", body="b3", complete=True))  # completes b3
    save_score(dec_store, score(content="c5", body="b3", complete=True))  # last day changed
    found = {s["data"]["content_sha256"][:2]: s["status"] for s in saved_scores(dec_store)}
    assert found == {"c1": "original", "c3": "revised", "c4": "completed", "c5": "revised"}


def test_a_full_month_first_score_is_original(dec_store):
    save_score(dec_store, score(complete=True))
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
])
def test_a_bad_score_is_refused(dec_store, change):
    with pytest.raises(ValueError):
        save_score(dec_store, score(**change))
    assert dec_store.list("scores/") == []


def test_a_backtest_forecast_has_no_live_row(store):
    bundle = make_bundle(month="2026-12", created="2026-11-06T12:00:00Z", kind="backtest")
    save_forecast(store, bundle)
    bid = bundle.manifest["forecast_id"]
    with pytest.raises(ValueError):
        save_score(store, score(forecast=bid))
    save_score(store, score(forecast=bid, backtest=DEC_DAYS[:-1]))
    [found] = saved_scores(store, bid)
    assert found["live"] is None and len(found["backtest"]["days"]) == 30
    assert found["forecast"]["kind"] == "backtest"


def test_live_and_backtest_rows_stay_separate(dec_store):
    save_score(dec_store, score(live=DEC_DAYS[10:30], backtest=DEC_DAYS[:10]))
    [found] = saved_scores(dec_store)
    assert found["live"]["days"] == iso(DEC_DAYS[10:30])
    assert found["backtest"]["days"] == iso(DEC_DAYS[:10])


# --- scorecard -------------------------------------------------------------------------


def test_scorecard_keeps_every_score_official_first(dec_store):
    fix = make_bundle(month="2026-12", created="2026-11-20T12:00:00Z", corrects=DEC_ID,
                      reason="a bug")
    save_forecast(dec_store, fix)
    fix_id = fix.manifest["forecast_id"]
    save_score(dec_store, score(metrics={"section": {"wape_pct": 900.0}}))   # a bad score
    save_score(dec_store, score(content="c2", complete=True, scored_at="2027-02-07T12:00:00Z"))
    save_score(dec_store, score(forecast=fix_id, metrics={"section": {"wape_pct": 5.0}}))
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
    assert [s["status"] for s in entries[0]["scores"]] == ["original", "completed"]
    assert entries[0]["scores"][0]["live"]["metrics"]["section"]["wape_pct"] == 900.0
    assert card["unreadable"] == [f"scores/{DEC_ID}/{'e' * 64}.json"]


def test_scorecard_without_forecasts_marks_no_official(dec_store):
    save_score(dec_store, score())
    card = build_scorecard(dec_store)
    assert [e["official"] for e in card["months"]["2026-12"]] == [None]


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
