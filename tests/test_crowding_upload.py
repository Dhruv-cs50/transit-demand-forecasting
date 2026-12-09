"""Raw hourly uploads (crowding/upload.py). All made up."""
import hashlib
import json
import logging
import subprocess
import sys
from datetime import date

import pytest

from crowding.upload import main, read_uploads, upload_file
from machine_learning_files.cloud_store import LocalStorage, PreconditionFailed

ROWS = b"2026-11-01,3,12,OA,7\n2026-11-01,4,OA,12,9\n"
SHA = hashlib.sha256(ROWS).hexdigest()
FOLDER = f"raw/hourly/{SHA[:12]}/"
URL = "https://example.com/made-up/date-hour-soo-dest-2026.csv.gz"
OTHER_SHA = "ab" * 32
OTHER = f"raw/hourly/{OTHER_SHA[:12]}/"


@pytest.fixture
def raw(tmp_path):
    path = tmp_path / "files" / "date-hour-soo-dest-2026.csv"
    path.parent.mkdir()
    path.write_bytes(ROWS)
    return path


@pytest.fixture
def bucket(tmp_path):
    root = tmp_path / "bucket"
    return f"file://{root}", LocalStorage(root)


def snapshot(store):
    return {o.name: (store.read_bytes(o.name), o.generation) for o in store.list()}


def run(raw, uri, *, url=URL, on="2026-12-03"):
    return main([str(raw), "--bucket", uri, "--source-url", url, "--downloaded-on", on])


def lines(capsys):
    out = capsys.readouterr()
    found = [json.loads(line) for line in out.out.splitlines() if line]
    return found, out


def test_upload_writes_the_file_and_its_source(raw, bucket, capsys):
    uri, store = bucket
    assert run(raw, uri) == 0
    assert store.read_bytes(FOLDER + raw.name)[0] == ROWS
    source = json.loads(store.read_bytes(FOLDER + "source.json")[0])
    assert source == {"sha256": SHA, "filename": raw.name, "size": len(ROWS),
                      "source_url": URL, "downloaded_on": "2026-12-03"}
    [line], out = lines(capsys)
    assert line["severity"] == "INFO" and line["status"] == "stored"
    assert line["sha256"] == SHA and line["object"] == FOLDER + raw.name
    assert "OA" not in out.out and out.err == ""


def test_source_json_is_written_last_and_everything_is_create_only(raw, bucket):
    _, store = bucket
    writes = []

    class Recording:
        def __getattr__(self, name):
            return getattr(store, name)

        def upload(self, src, name, *, if_generation_match=None):
            writes.append((name, if_generation_match))
            return store.upload(src, name, if_generation_match=if_generation_match)

        def write_bytes(self, name, data, *, if_generation_match):
            writes.append((name, if_generation_match))
            return store.write_bytes(name, data, if_generation_match=if_generation_match)

    upload_file(Recording(), raw, source_url=URL, downloaded_on=date(2026, 12, 3))
    assert writes == [(FOLDER + raw.name, 0), (FOLDER + "source.json", 0)]


def test_re_uploading_the_same_file_changes_nothing(raw, bucket, capsys):
    uri, store = bucket
    assert run(raw, uri) == 0
    before = snapshot(store)
    capsys.readouterr()
    assert run(raw, uri) == 0
    assert snapshot(store) == before
    [line], _ = lines(capsys)
    assert line["status"] == "already_stored"


def test_a_different_source_is_kept_as_first_recorded(raw, bucket, capsys):
    uri, store = bucket
    assert run(raw, uri) == 0
    before = snapshot(store)
    capsys.readouterr()
    assert run(raw, uri, url="https://example.com/other.csv", on="2026-12-05") == 0
    assert snapshot(store) == before
    [line], _ = lines(capsys)
    assert line["severity"] == "WARNING" and line["status"] == "already_stored"
    assert line["source_differs"] is True


def test_a_different_file_never_replaces_one(raw, bucket, capsys):
    uri, store = bucket
    # A different file whose sha256 shares the first 12 hex digits (made by hand).
    store.write_bytes(FOLDER + raw.name, b"other bytes", if_generation_match=0)
    store.write_bytes(FOLDER + "source.json", json.dumps({
        "sha256": SHA[:12] + "0" * 52, "filename": raw.name, "size": 11,
        "source_url": URL, "downloaded_on": "2026-12-01"}).encode(), if_generation_match=0)
    before = snapshot(store)
    assert run(raw, uri) == 1
    assert snapshot(store) == before
    [line], out = lines(capsys)
    assert line["severity"] == "ERROR" and "Traceback" not in out.out + out.err


def test_a_partial_upload_is_finished_after_checking_the_stored_bytes(raw, bucket):
    uri, store = bucket
    store.write_bytes(FOLDER + raw.name, ROWS, if_generation_match=0)
    stored = snapshot(store)
    assert run(raw, uri) == 0
    assert {k: v for k, v in snapshot(store).items() if k in stored} == stored
    assert json.loads(store.read_bytes(FOLDER + "source.json")[0])["sha256"] == SHA


def test_a_partial_upload_with_other_bytes_is_refused(raw, bucket):
    uri, store = bucket
    store.write_bytes(FOLDER + raw.name, b"cut off", if_generation_match=0)
    before = snapshot(store)
    assert run(raw, uri) == 1
    assert snapshot(store) == before


def test_a_file_named_source_json_is_refused(tmp_path, bucket):
    uri, store = bucket
    path = tmp_path / "source.json"
    path.write_bytes(ROWS)
    assert run(path, uri) == 1
    assert store.list() == []


@pytest.mark.parametrize("args", [
    dict(url="ftp://example.com/x.csv"),
    dict(url=""),
    dict(on="2026-13-01"),
])
def test_bad_arguments_exit_without_writing(raw, bucket, capsys, args):
    uri, store = bucket
    assert run(raw, uri, **args) != 0
    assert store.list() == []
    out = capsys.readouterr()
    for line in (out.out + out.err).splitlines():
        json.loads(line)


def test_a_missing_file_exits_one(tmp_path, bucket, capsys):
    uri, store = bucket
    assert run(tmp_path / "nope.csv", uri) == 1
    assert store.list() == []
    [line], _ = lines(capsys)
    assert line["severity"] == "ERROR"


def test_read_uploads_lists_recorded_sources(raw, bucket):
    uri, store = bucket
    run(raw, uri)
    [found] = read_uploads(store)
    assert found["sha256"] == SHA and found["object"] == FOLDER + raw.name


def test_the_command_runs_as_a_module(raw, bucket):
    uri, store = bucket
    done = subprocess.run(
        [sys.executable, "-m", "crowding.upload", str(raw), "--bucket", uri,
         "--source-url", URL, "--downloaded-on", "2026-12-03"],
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["status"] == "stored"
    assert store.read_bytes(FOLDER + raw.name)[0] == ROWS


def record(**changes):
    return {"sha256": SHA, "filename": "date-hour-soo-dest-2026.csv", "size": len(ROWS),
            "source_url": URL, "downloaded_on": "2026-12-03", **changes}


def put_record(store, folder, content):
    data = content if isinstance(content, bytes) else json.dumps(content).encode()
    store.write_bytes(folder + "source.json", data, if_generation_match=0)


def skip_lines(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "crowding.upload"]


def other(**changes):
    """A record for OTHER's file, in OTHER's folder, with one field made bad."""
    return record(**{"sha256": OTHER_SHA, **changes})


@pytest.mark.parametrize("content", [
    other(sha256=5),                                    # not text
    other(sha256=OTHER_SHA.upper()),                    # not lower-case hex
    other(filename=5),
    other(filename="../../serving/current.json"),       # not one path segment
    other(filename=".."),
    other(filename=""),
    other(filename="source.json"),
    other(filename=".hidden"),
    other(size="42"),
    other(size=True),
    other(size=-1),
    other(source_url=["x"]),
    other(downloaded_on=20261203),
    b'{"x":' + b"[" * 200_000 + b"]" * 200_000 + b"}",  # too deep to parse
    b"\xff\xfe not text",
    b"[]",
], ids=lambda c: "raw" if isinstance(c, bytes) else None)
def test_read_uploads_skips_a_bad_source_record(raw, bucket, caplog, content):
    uri, store = bucket
    assert run(raw, uri) == 0
    # Store the file the record names (where a store can hold that name), so only the
    # bad field can be why the record is skipped.
    name = content.get("filename") if isinstance(content, dict) else None
    for stored in {"date-hour-soo-dest-2026.csv", name}:
        if isinstance(stored, str) and stored and "/" not in stored and stored != "source.json":
            try:
                store.write_bytes(OTHER + stored, b"x", if_generation_match=0)
            except ValueError:   # LocalStorage refuses names like ".."
                pass
    put_record(store, OTHER, content)
    with caplog.at_level(logging.WARNING, logger="crowding.upload"):
        found = read_uploads(store)
    assert [r["object"] for r in found] == [FOLDER + raw.name]
    [line] = skip_lines(caplog)
    assert line["event"] == "upload_skipped" and line["object"] == OTHER + "source.json"
    assert "OA" not in caplog.text


def test_read_uploads_accepts_a_good_record_in_its_own_folder(bucket):
    _, store = bucket
    store.write_bytes(OTHER + "date-hour-soo-dest-2026.csv", b"x", if_generation_match=0)
    put_record(store, OTHER, other())
    assert [r["object"] for r in read_uploads(store)] == [OTHER + "date-hour-soo-dest-2026.csv"]


def test_read_uploads_needs_the_whole_twelve_digit_folder(bucket, caplog):
    _, store = bucket
    folder = f"raw/hourly/{OTHER_SHA[:6]}/"            # a prefix of the sha, not 12 hex
    store.write_bytes(folder + "date-hour-soo-dest-2026.csv", b"x", if_generation_match=0)
    put_record(store, folder, other())
    with caplog.at_level(logging.WARNING, logger="crowding.upload"):
        assert read_uploads(store) == []
    assert len(skip_lines(caplog)) == 1


def test_read_uploads_skips_a_record_in_another_files_folder(bucket, caplog):
    _, store = bucket
    folder = "raw/hourly/000000000000/"
    store.write_bytes(folder + "date-hour-soo-dest-2026.csv", ROWS, if_generation_match=0)
    put_record(store, folder, record())                # SHA doesn't start 000000000000
    with caplog.at_level(logging.WARNING, logger="crowding.upload"):
        assert read_uploads(store) == []
    assert len(skip_lines(caplog)) == 1


def test_read_uploads_skips_a_record_whose_file_is_missing(bucket, caplog):
    _, store = bucket
    put_record(store, FOLDER, record())
    with caplog.at_level(logging.WARNING, logger="crowding.upload"):
        assert read_uploads(store) == []
    assert len(skip_lines(caplog)) == 1


def test_a_bad_stored_record_refuses_the_upload_with_a_message(raw, bucket, capsys):
    uri, store = bucket
    store.write_bytes(FOLDER + raw.name, ROWS, if_generation_match=0)
    put_record(store, FOLDER, record(filename=["x"]))
    before = snapshot(store)
    assert run(raw, uri) == 1
    assert snapshot(store) == before
    [line], _ = lines(capsys)
    assert line["error"].startswith("UploadError: ")


def test_the_loser_of_a_race_names_the_stored_file(raw, bucket, tmp_path):
    _, store = bucket
    winner = tmp_path / "files" / "first-name.csv"
    winner.write_bytes(ROWS)

    class Racing:
        """Another upload of the same bytes, under another name, runs to the end after
        this one has looked at the folder and before it stores its file."""

        def __getattr__(self, name):
            return getattr(store, name)

        def upload(self, src, name, *, if_generation_match=None):
            upload_file(store, winner, source_url=URL, downloaded_on=date(2026, 12, 2))
            return store.upload(src, name, if_generation_match=if_generation_match)

    result = upload_file(Racing(), raw, source_url=URL, downloaded_on=date(2026, 12, 3))
    assert result["status"] == "already_stored"
    assert result["object"] == FOLDER + "first-name.csv"
    assert result["source_differs"] is True
    assert json.loads(store.read_bytes(FOLDER + "source.json")[0])["filename"] == "first-name.csv"


def test_a_lost_race_to_a_different_file_is_refused(raw, bucket):
    _, store = bucket

    class Racing:
        def __getattr__(self, name):
            return getattr(store, name)

        def write_bytes(self, name, data, *, if_generation_match):
            if name == FOLDER + "source.json":
                put_record(store, FOLDER, record(sha256=SHA[:12] + "0" * 52))
            return store.write_bytes(name, data, if_generation_match=if_generation_match)

    with pytest.raises(Exception) as caught:
        upload_file(Racing(), raw, source_url=URL, downloaded_on=date(2026, 12, 3))
    assert type(caught.value).__name__ == "UploadError"
    assert not isinstance(caught.value, PreconditionFailed)


@pytest.mark.parametrize("uri", ["s3://bucket", "gs://", "gs://bucket/prefix", "file://",
                                 "bucket"])
def test_a_bad_bucket_is_an_argument_error(raw, tmp_path, capsys, uri):
    assert run(raw, uri) == 2
    [line], out = lines(capsys)
    assert line["severity"] == "ERROR" and "--bucket" in line["error"]
    assert out.err == ""
