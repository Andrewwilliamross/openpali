"""Verify raw bytes and source contracts before admitting rows to the private validated store."""

import json
import math
import os
import tempfile
from datetime import datetime
from pathlib import Path

from .storage import digest, encode, rows_at, write

SCHEMAS = json.loads(Path(__file__).with_name("schemas.json").read_bytes())


class SchemaError(ValueError):
    pass


def valid(kind, value):
    if kind in {"string", "text", "esriFieldTypeGlobalID", "esriFieldTypeString"}:
        return isinstance(value, str)
    if kind in {
        "integer",
        "esriFieldTypeOID",
        "esriFieldTypeInteger",
        "esriFieldTypeSmallInteger",
        "esriFieldTypeDate",
    }:
        return type(value) is int
    if kind in {"number", "esriFieldTypeDouble"}:
        try:
            return (
                type(value) in (int, float)
                or (kind == "number" and isinstance(value, str))
            ) and math.isfinite(float(value))
        except ValueError:
            return False
    if kind == "calendar_date":
        try:
            datetime.fromisoformat(value)
            return True
        except (TypeError, ValueError):
            return False
    if kind in {"url", "location", "point", "esriFieldTypeGeometry"}:
        return isinstance(value, dict)
    return False


def validate(sid, layer, rows, *, legacy=False):
    spec = SCHEMAS[sid]
    fields = spec["fields"]
    advertised = {f["name"]: f for f in layer["fields"]}
    if len(advertised) != len(layer["fields"]):
        raise SchemaError(f"{sid} advertises duplicate field names")
    if advertised.keys() != fields.keys():
        raise SchemaError(
            f"{sid} v{spec['version']} upstream fields changed: {sorted(advertised.keys() ^ fields.keys())}"
        )
    required = set()
    for k, (kind, mandatory) in fields.items():
        if mandatory:
            required.add(k)
        if spec["mode"] == "arcgis_rest" and kind != "esriFieldTypeGeometry":
            if (not advertised[k].get("nullable", True)) != mandatory:
                raise SchemaError(f"{sid}.{k} upstream nullability changed")
        if spec["mode"] in {"socrata", "arcgis_rest"} and not (
            legacy and spec["mode"] == "socrata"
        ):
            if advertised[k].get("type") != kind:
                raise SchemaError(f"{sid}.{k} upstream type changed")
    for i, row in enumerate(rows):
        if required - row.keys() or row.keys() - fields.keys():
            raise SchemaError(f"{sid} row {i} unexpected or missing fields")
        for k, v in row.items():
            kind, mandatory = fields[k]
            if v is None:
                ok = not mandatory or kind == "null"
            elif kind == "events":
                width = 2 if k == "history" else 3
                ok = isinstance(v, list) and all(
                    isinstance(e, list)
                    and len(e) == width
                    and all(isinstance(x, str) for x in e)
                    and valid("calendar_date", e[2 if k == "clearances" else 1])
                    for e in v
                )
            else:
                ok = valid(kind, v)
            if not ok:
                raise SchemaError(f"{sid} row {i} column {k} expected {kind}")


def ingest(sid, raw, root, *, legacy=False):
    meta = json.loads((raw / "manifest.json").read_bytes())
    rows = rows_at(raw)
    if meta["source_id"] != sid:
        raise SchemaError(f"{sid} source identity changed")
    layer = (raw / "layer.json").read_bytes()
    if "schema_sha256" in meta and digest(layer) != meta["schema_sha256"]:
        raise SchemaError(f"{sid} metadata checksum mismatch")
    validate(sid, json.loads(layer), rows, legacy=legacy)
    version = SCHEMAS[sid]["version"]
    dest = root / sid / str(version) / meta["rows_sha256"]
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            staged = Path(tmp) / "source"
            write(staged / "rows.json.gz", (raw / "rows.json.gz").read_bytes())
            write(staged / "manifest.json", encode({**meta, "schema_version": version}))
            os.rename(staged, dest)
    return dest
