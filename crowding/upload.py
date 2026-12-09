"""Upload one raw BART hourly file to the crowding bucket, create-only.

    python -m crowding.upload FILE --bucket URI --source-url URL --downloaded-on DATE

Writes `raw/hourly/<first 12 hex of sha256>/<filename>`, then `source.json` beside it:
`{"sha256", "filename", "size", "source_url", "downloaded_on"}`. Both are create-only.
Uploading the same file again writes nothing and exits 0, even if the source given
differs (the first record stays, and a WARNING says so). A different file never
replaces one: that exits 1. If an earlier run stopped after the file but before
`source.json`, the stored bytes are checked, then `source.json` is written.

Logs are one JSON object per line on stdout, with `severity`. They never include the
file's rows or a traceback. Exit codes: 0 stored or already stored; 1 refused or
failed; 2 bad arguments (a bad `--bucket` included).

`read_uploads` (for the monthly job) skips any `source.json` it can't trust, logging
one JSON line on logger `crowding.upload`, and never stops on a malformed record.

Kept light on purpose: no pandas, and nothing from `crowding.evaluate`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

from machine_learning_files.cloud_store import PreconditionFailed, Store, open_store

PREFIX = "raw/hourly/"
SOURCE = "source.json"
SOURCE_KEYS = ("sha256", "filename", "size", "source_url", "downloaded_on")
_CHUNK = 1 << 20
_SHA = re.compile(r"[0-9a-f]{64}")

log = logging.getLogger(__name__)


class UploadError(RuntimeError):
    """The upload was refused. The message never contains file contents."""


class _UsageError(Exception):
    pass


def _log(severity: str, **fields) -> None:
    print(json.dumps({"severity": severity, **fields}, sort_keys=True), flush=True)


def _hash_file(path: Path) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _record_bytes(record: dict) -> bytes:
    return (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _check_filename(name: object) -> None:
    """A raw file's name is one plain path segment: no '/', not hidden, not '.' or
    '..', and not source.json."""
    if (not isinstance(name, str) or not name or "/" in name or "\\" in name
            or name.startswith(".") or name == SOURCE):
        raise UploadError("a raw file needs a plain file name, not a path, a hidden "
                          "name or source.json")


def _read_record(raw: bytes) -> dict:
    """A stored source.json, checked field by field. Raises UploadError."""
    try:
        record = json.loads(raw)
    except MemoryError:
        raise
    except Exception:   # not JSON, not UTF-8, or nested too deep to parse
        raise UploadError("the stored source.json is not JSON") from None
    if not isinstance(record, dict) or set(record) != set(SOURCE_KEYS):
        raise UploadError("the stored source.json is not a source record")
    if not isinstance(record["sha256"], str) or not _SHA.fullmatch(record["sha256"]):
        raise UploadError("the stored source.json has no valid sha256")
    _check_filename(record["filename"])
    if type(record["size"]) is not int or record["size"] < 0:
        raise UploadError("the stored source.json has no valid size")
    if not isinstance(record["source_url"], str) or not isinstance(record["downloaded_on"], str):
        raise UploadError("the stored source.json has a field that isn't text")
    return record


def _stored_sha(store: Store, name: str) -> str:
    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / "stored"
        store.download(name, local)
        return _hash_file(local)[0]


def _check_source(source_url: str, downloaded_on: date) -> None:
    if not isinstance(source_url, str) or not source_url.startswith(("https://", "http://")) \
            or len(source_url) <= len("https://") or any(c.isspace() for c in source_url):
        raise UploadError("--source-url must be an http(s) URL")
    if not isinstance(downloaded_on, date):
        raise UploadError("--downloaded-on must be a date")


def upload_file(store: Store, path: Path, *, source_url: str, downloaded_on: date) -> dict:
    """Store `path` create-only. Returns `{"status": "stored" | "already_stored",
    "object", "sha256", "source_differs"}`. Raises UploadError if refused."""
    _check_source(source_url, downloaded_on)
    path = Path(path)
    if not path.is_file():
        raise UploadError("FILE is not a readable file")
    filename = path.name
    try:
        _check_filename(filename)
    except UploadError:
        raise UploadError(f"a raw file can't be named {filename!r}") from None
    sha, size = _hash_file(path)
    folder = f"{PREFIX}{sha[:12]}/"
    record = {"sha256": sha, "filename": filename, "size": size,
              "source_url": source_url, "downloaded_on": downloaded_on.isoformat()}

    found = store.read_bytes(folder + SOURCE)
    if found is not None:
        stored = _read_record(found[0])
        if stored["sha256"] != sha:
            raise UploadError(f"a different file is already stored in {folder}")
        names = {o.name for o in store.list(folder)}
        if folder + stored["filename"] not in names:
            raise UploadError(f"{folder} has source.json but not its file")
        differs = any(stored[k] != record[k] for k in ("filename", "source_url",
                                                       "downloaded_on"))
        return {"status": "already_stored", "object": folder + stored["filename"],
                "sha256": sha, "source_differs": differs}

    others = {o.name for o in store.list(folder)} - {folder + filename}
    if others:
        raise UploadError(f"{folder} holds other objects but no source.json")
    name = folder + filename
    try:
        store.upload(path, name, if_generation_match=0)
    except PreconditionFailed:
        if _stored_sha(store, name) != sha:
            raise UploadError(f"{name} already holds a different file") from None
    try:
        store.write_bytes(folder + SOURCE, _record_bytes(record), if_generation_match=0)
    except PreconditionFailed:   # another upload of the same folder finished first
        again = store.read_bytes(folder + SOURCE)
        stored = None if again is None else _read_record(again[0])
        if stored is None or stored["sha256"] != sha:
            raise UploadError(f"a different file is already stored in {folder}") from None
        return {"status": "already_stored", "object": folder + stored["filename"],
                "sha256": sha,
                "source_differs": any(stored[k] != record[k] for k in (
                    "filename", "source_url", "downloaded_on"))}
    return {"status": "stored", "object": name, "sha256": sha, "source_differs": False}


def read_uploads(store: Store) -> list[dict]:
    """Every recorded upload: its `source.json` fields plus `object`, the file's name.

    A record is left out, and logged as one JSON line (`upload_skipped`, never its
    contents), if it can't be read or checked, sits in another file's folder (the
    folder must be its sha256's first 12 hex), or names a file that isn't stored
    beside it. Store errors propagate.
    """
    names = {obj.name for obj in store.list(PREFIX)}
    found = []
    for name in sorted(names):
        parts = name.split("/")
        if len(parts) != 4 or parts[3] != SOURCE:
            continue
        got = store.read_bytes(name)
        try:
            record = _read_record(got[0] if got else b"")
            if record["sha256"][:12] != parts[2]:
                raise UploadError("source.json is in another file's folder")
            obj = f"{PREFIX}{parts[2]}/{record['filename']}"
            if obj not in names:
                raise UploadError("the file source.json names isn't stored")
        except UploadError as e:
            log.warning(json.dumps({"event": "upload_skipped", "object": name,
                                    "reason": str(e)}, sort_keys=True))
            continue
        found.append({**record, "object": obj})
    return found


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):   # argparse would print plain text and exit
        raise _UsageError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m crowding.upload",
                     description="Upload one raw hourly file, create-only.")
    parser.add_argument("file", type=Path, metavar="FILE")
    parser.add_argument("--bucket", required=True, help="gs://<bucket> or file:///<path>")
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--downloaded-on", required=True, help="YYYY-MM-DD")
    return parser


def _safe(error: BaseException) -> str:
    """Our own messages in full; anything else by type only, since a library message
    could quote file contents or credentials."""
    if isinstance(error, (UploadError, PreconditionFailed)):
        return f"{type(error).__name__}: {error}"
    return f"{type(error).__name__} (message not shown)"


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        try:
            downloaded_on = date.fromisoformat(args.downloaded_on)
        except ValueError:
            raise _UsageError("--downloaded-on must be YYYY-MM-DD") from None
        try:
            store = open_store(args.bucket)   # checks the URI only; nothing is read
        except ValueError:
            raise _UsageError("--bucket must be gs://<bucket> or file:///<path>") from None
    except _UsageError as e:
        _log("ERROR", event="upload_failed", error=f"bad arguments: {e}")
        return 2
    try:
        result = upload_file(store, args.file, source_url=args.source_url,
                             downloaded_on=downloaded_on)
    except Exception as e:   # no traceback: it can show library messages
        _log("ERROR", event="upload_failed", error=_safe(e))
        return 1
    severity = "WARNING" if result["source_differs"] else "INFO"
    _log(severity, event="upload", **result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
