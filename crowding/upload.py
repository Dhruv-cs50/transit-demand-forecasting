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
failed; 2 bad arguments.

Kept light on purpose: no pandas, and nothing from `crowding.evaluate`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from datetime import date
from pathlib import Path

from machine_learning_files.cloud_store import PreconditionFailed, Store, open_store

PREFIX = "raw/hourly/"
SOURCE = "source.json"
SOURCE_KEYS = ("sha256", "filename", "size", "source_url", "downloaded_on")
_CHUNK = 1 << 20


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


def _read_record(raw: bytes) -> dict:
    try:
        record = json.loads(raw)
    except ValueError:
        raise UploadError("the stored source.json is not JSON") from None
    if not isinstance(record, dict) or set(record) != set(SOURCE_KEYS):
        raise UploadError("the stored source.json is not a source record")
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
    if filename == SOURCE or filename.startswith(".") or "/" in filename:
        raise UploadError(f"a raw file can't be named {filename!r}")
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
        if again is None or _read_record(again[0])["sha256"] != sha:
            raise UploadError(f"a different file is already stored in {folder}") from None
        return {"status": "already_stored", "object": name, "sha256": sha,
                "source_differs": _read_record(again[0]) != record}
    return {"status": "stored", "object": name, "sha256": sha, "source_differs": False}


def read_uploads(store: Store) -> list[dict]:
    """Every recorded upload: its `source.json` fields plus `object`, the file's name.
    A folder without a readable `source.json` is left out."""
    found = []
    for obj in store.list(PREFIX):
        parts = obj.name.split("/")
        if len(parts) != 4 or parts[3] != SOURCE:
            continue
        got = store.read_bytes(obj.name)
        try:
            record = _read_record(got[0] if got else b"")
        except UploadError:
            continue
        if not record["sha256"].startswith(parts[2]):
            continue
        found.append({**record, "object": f"{PREFIX}{parts[2]}/{record['filename']}"})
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
    except _UsageError as e:
        _log("ERROR", event="upload_failed", error=f"bad arguments: {e}")
        return 2
    try:
        store = open_store(args.bucket)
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
