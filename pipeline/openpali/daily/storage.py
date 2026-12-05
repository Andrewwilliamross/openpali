"""Local transaction boundaries. Publish only complete files and directories."""

import gzip
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(body):
    return hashlib.sha256(body).hexdigest()


def write(path, body, *, replace=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        try:
            temp.write(body)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            if replace:
                os.replace(temp.name, path)
            else:
                os.link(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def rows_at(folder):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    body = gzip.decompress((folder / "rows.json.gz").read_bytes())
    if manifest["status"] != "complete" or digest(body) != manifest["rows_sha256"]:
        raise ValueError(f"snapshot integrity failure in {folder}")
    rows = json.loads(body)
    if len(rows) != manifest["rows"]:
        raise ValueError(f"row count mismatch in {folder}")
    return rows
