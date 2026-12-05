"""Daily full-field raw snapshots of every source marked ``snapshot.enabled`` in the data index.

Upstream layers show current state only and overwrite it, so the time dimension
exists only if we archive it. Each run writes, per source,
``data/raw/snapshots/<source_id>/<UTC timestamp>/`` with ``rows.json.gz`` (all
fields, all rows), ``layer.json`` (upstream schema) and ``manifest.json``, and
appends one line per source to ``data/raw/snapshots/log.jsonl``. No database
writes. A failed source is logged and does not stop the others.

Run from the repo root:
  pipeline/.venv/bin/python pipeline/openpali/discovery/snapshot.py [--only SOURCE_ID]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

INDEX = Path("Docs/DataIndex/sources.yaml")
ROOT = Path("data/raw/snapshots")
BATCH = 500


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def call(client: httpx.Client, url: str, params: dict, *, post: bool = False) -> dict:
    """One ArcGIS request with brief retries; an error payload is a failure."""
    last: Exception | None = None
    attempts = 1 if getattr(client, "retries_transport", False) else 3
    for attempt in range(attempts):
        try:
            response = client.post(url, data=params) if post else client.get(url, params=params)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or "error" in data:
                raise ValueError(f"ArcGIS error: {str(data)[:300]}")
            return data
        except (httpx.HTTPError, ValueError) as error:
            if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in {401,403,404}:
                raise
            if attempt + 1 == attempts:
                raise
            last = error
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def fetch_arcgis(client: httpx.Client, url: str, where: str) -> tuple[dict, list[dict]]:
    """Freeze object IDs first, then require every ID exactly once."""
    layer = call(client, url, {"f": "json"})
    frozen = call(client, url + "/query", {"f": "json", "where": where, "returnIdsOnly": "true"})
    oid, ids = frozen["objectIdFieldName"], sorted(frozen.get("objectIds") or [])
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("empty or duplicate object ID inventory")
    rows: list[dict] = []
    for start in range(0, len(ids), BATCH):
        batch = ids[start : start + BATCH]
        page = call(
            client,
            url + "/query",
            {"f": "json", "objectIds": ",".join(map(str, batch)), "outFields": "*",
             "returnGeometry": "false"},
            post=True,
        )
        got = [feature["attributes"] for feature in page["features"]]
        if page.get("exceededTransferLimit") or {r[oid] for r in got} != set(batch) or len(got) != len(batch):
            raise ValueError("source omitted, duplicated, or truncated a requested batch")
        rows.extend(got)
    layer["inventory"] = {"count":len(ids),"sha256":hashlib.sha256(json.dumps(ids,separators=(",",":")).encode()).hexdigest()}
    return layer, rows


def latest_rows(source_id: str) -> list[dict]:
    runs = sorted((ROOT / source_id).glob("*/rows.json.gz"))
    if not runs:
        raise ValueError(f"no snapshot of {source_id} to take keys from")
    return json.loads(gzip.decompress(runs[-1].read_bytes()))


def _socrata_layer(view: dict) -> dict:
    return {
        "fields": [{"name": c["fieldName"]} for c in view.get("columns", [])],
        "editingInfo": {"lastEditDate": (view.get("rowsUpdatedAt") or 0) * 1000 or None},
        "name": view.get("name"),
    }


def _socrata_where(client: httpx.Client, host: str, dataset: str, where: str) -> list[dict]:
    """Every row matching a filter, paged in a stable order."""
    rows: list[dict] = []
    while True:
        page = client.get(f"https://{host}/resource/{dataset}.json",
                          params={"$where": where, "$order": ":id", "$limit": 20000, "$offset": len(rows)})
        page.raise_for_status()
        got = page.json()
        rows.extend(got)
        if len(got) < 20000:
            break
        time.sleep(1)
    if not rows:
        raise ValueError("Socrata filter returned no rows")
    return rows


def fetch_socrata(client: httpx.Client, url: str, config: dict) -> tuple[dict, list[dict]]:
    """Pull every row of a Socrata dataset whose key matches a permit we already hold.

    City-wide datasets run to millions of rows; the Palisades slice is selected by
    the permit numbers in the latest snapshot of ``keys_from``.
    """
    host, dataset = url.split("/")[2], url.rstrip("/").split("/")[-1].removesuffix(".json")
    meta = client.get(f"https://{host}/api/views/{dataset}.json")
    meta.raise_for_status()
    view = meta.json()
    if config.get("where"):
        return _socrata_layer(view), _socrata_where(client, host, dataset, config["where"])
    separator = " " if config.get("key_format") == "space" else "-"
    keys = sorted({str(r[config["keys_from_field"]]).replace("-", separator)
                   for r in latest_rows(config["keys_from"]) if r.get(config["keys_from_field"])})
    field, rows = config["key_field"], []
    for start in range(0, len(keys), 80):
        quoted = ",".join("'" + k.replace("'", "''") + "'" for k in keys[start : start + 80])
        page = client.get(f"https://{host}/resource/{dataset}.json",
                          params={"$where": f"{field} in ({quoted})", "$limit": 50000})
        page.raise_for_status()
        got = page.json()
        if len(got) >= 50000:
            raise ValueError("Socrata page hit its row limit; shrink the key batch")
        rows.extend(got)
        time.sleep(0.2)
    layer = {
        "fields": [{"name": c["fieldName"]} for c in view.get("columns", [])],
        "editingInfo": {"lastEditDate": (view.get("rowsUpdatedAt") or 0) * 1000 or None},
        "name": view.get("name"), "keys_requested": len(keys),
    }
    return layer, rows


def fetch_json_list(client: httpx.Client, url: str) -> tuple[dict, list[dict]]:
    """A dashboard backend that answers one GET with the whole list of records."""
    response = client.get(url)
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError("expected a non-empty JSON list of records")
    return {"fields": [{"name": name} for name in sorted({k for r in rows for k in r})]}, rows


def snapshot_source(client: httpx.Client, source: dict) -> dict:
    started = utc_now()
    config = source["snapshot"]
    if config.get("kind") == "json_list":
        layer, rows = fetch_json_list(client, source["url"])
    elif source["access_method"] == "socrata":
        layer, rows = fetch_socrata(client, source["url"], config)
    else:
        layer, rows = fetch_arcgis(client, source["url"], config.get("where", "1=1"))
    body = json.dumps(rows, sort_keys=True).encode()
    stamp_field = config.get("upstream_timestamp_field")
    stamps = [r[stamp_field] for r in rows if stamp_field and r.get(stamp_field)]
    last_edit = (layer.get("editingInfo") or {}).get("lastEditDate")
    to_iso = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat() if ms else None
    run = ROOT / source["id"] / started.strftime("%Y%m%dT%H%M%SZ")
    run.mkdir(parents=True, exist_ok=False)
    (run / "rows.json.gz").write_bytes(gzip.compress(body, mtime=0))
    (run / "layer.json").write_text(json.dumps(layer, sort_keys=True))
    manifest = {
        "source_id": source["id"], "url": source["url"], "where": config.get("where") or config.get("keys_from"),
        "status": "complete", "ingested_at": started.isoformat(),
        "finished_at": utc_now().isoformat(), "rows": len(rows),
        "fields": [f["name"] for f in layer.get("fields", [])],
        "rows_sha256": hashlib.sha256(body).hexdigest(),
        "upstream_last_edit": to_iso(last_edit),
        "upstream_max_timestamp_field": to_iso(max(stamps)) if stamps else None,
        "path": str(run),
    }
    (run / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="snapshot a single source id")
    args = parser.parse_args()
    sources = [
        s for s in yaml.safe_load(INDEX.read_text())["sources"]
        if (s.get("snapshot") or {}).get("enabled")
        and (s.get("access_method") in ("arcgis_rest", "socrata") or s["snapshot"].get("kind") == "json_list")
        and args.only in (None, s["id"])
    ]
    ROOT.mkdir(parents=True, exist_ok=True)
    failures = 0
    with httpx.Client(timeout=90, follow_redirects=False) as client:
        for source in sources:
            try:
                entry = snapshot_source(client, source)
            except Exception as error:  # one failed source must not block the others
                failures += 1
                entry = {"source_id": source["id"], "status": "failed",
                         "ingested_at": utc_now().isoformat(), "error": f"{type(error).__name__}: {error}"[:500]}
            with (ROOT / "log.jsonl").open("a") as log:
                log.write(json.dumps(entry, sort_keys=True) + "\n")
            print(entry["source_id"], entry["status"], entry.get("rows", entry.get("error")))
    return 1 if failures or not sources else 0


if __name__ == "__main__":
    raise SystemExit(main())
