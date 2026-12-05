"""Daily source inventory, bounded retries, immutable snapshots and resumable checkpoints."""

import gzip
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

from openpali.discovery.snapshot import fetch_arcgis
from .pcis import extract
from .storage import digest, encode, now, rows_at, write

INDEX = Path("Docs/DataIndex/sources.yaml")


class Client:
    retries_transport = True

    def __init__(self, http, interval=0.5):
        self.http = http
        self.interval = interval

    def request(self, method, url, **kwargs):
        for attempt in range(4):
            time.sleep(self.interval)
            try:
                response = self.http.request(method, url, **kwargs)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                if (
                    exc.response.status_code not in {408, 429, 500, 502, 503, 504}
                    or attempt == 3
                ):
                    raise
                from email.utils import parsedate_to_datetime

                delay = exc.response.headers.get("Retry-After", "0")
                try:
                    delay = float(delay)
                except ValueError:
                    delay = (
                        parsedate_to_datetime(delay) - datetime.now(timezone.utc)
                    ).total_seconds()
                time.sleep(max(delay, 2**attempt))
            except httpx.TransportError:
                if attempt == 3:
                    raise
                time.sleep(2**attempt)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


def sources():
    indexed = yaml.safe_load(INDEX.read_bytes())["sources"]
    selected = [s for s in indexed if (s.get("snapshot") or {}).get("enabled")]
    if len({s["id"] for s in selected}) != len(selected):
        raise ValueError("duplicate indexed source")
    return sorted(selected, key=lambda s: bool(s["snapshot"].get("keys_from")))


def require_inventory(expected, received):
    if (
        len(set(expected)) != len(expected)
        or len(received) != len(expected)
        or set(received) != set(expected)
    ):
        raise ValueError("incomplete or duplicate row identities")


def inventory_record(ids):
    return {"count": len(ids), "sha256": digest(encode(sorted(ids)))}


def socrata(client, source, keys):
    config, url = source["snapshot"], source["url"]
    meta_url = url.replace("/resource/", "/api/views/")
    view = client.get(meta_url).json()
    filters = []
    if "where" in config:
        filters.append(config["where"])
    else:
        for start in range(0, len(keys), 150):
            batch = [
                k.replace("-", " ") if config["key_format"] == "space" else k
                for k in keys[start : start + 150]
            ]
            quoted = ",".join("'" + k.replace("'", "''") + "'" for k in batch)
            filters.append(f"{config['key_field']} in ({quoted})")
    rows, inventory = [], []
    for condition in filters:
        count = int(
            client.get(
                url, params={"$where": condition, "$select": "count(*) as n"}
            ).json()[0]["n"]
        )
        before = len(inventory)
        for select in (":id as openpali_row_id", "*, :id as openpali_row_id"):
            offset = 0
            while True:
                page = client.get(
                    url,
                    params={
                        "$where": condition,
                        "$select": select,
                        "$order": ":id",
                        "$limit": 10000,
                        "$offset": offset,
                    },
                ).json()
                if select.startswith("*"):
                    rows.extend(page)
                else:
                    inventory.extend(r["openpali_row_id"] for r in page)
                if len(page) < 10000:
                    break
                offset += len(page)
        if len(inventory) - before != count:
            raise ValueError("truncated Socrata identity inventory")
    require_inventory(inventory, [r.pop("openpali_row_id") for r in rows])
    end = client.get(meta_url).json()
    if any(view[k] != end[k] for k in ("rowsUpdatedAt", "columns")):
        raise ValueError("Socrata view changed during collection")
    return {
        "inventory": inventory_record(inventory),
        "fields": [
            {"name": c["fieldName"], "type": c["dataTypeName"]} for c in view["columns"]
        ],
    }, rows


def fetch(client, source, run):
    config, url = source["snapshot"], source["url"]
    keys = []
    if dep := config.get("keys_from"):
        keys = sorted(
            {
                r[config["keys_from_field"]]
                for r in rows_at(run / dep)
                if r.get(config["keys_from_field"])
            }
        )
        if not keys:
            raise ValueError("empty permit inventory")
    if source["access_method"] == "arcgis_rest":
        return fetch_arcgis(client, url, config["where"])
    if source["access_method"] == "socrata":
        return socrata(client, source, keys)
    if config.get("kind") == "json_list":
        ids = [r["projectNumber"].strip() for r in client.get(url).json()]
        rows = client.get(url).json()
        require_inventory(ids, [r["projectNumber"].strip() for r in rows])
        if not ids or not all(ids):
            raise ValueError("invalid Malibu project inventory")
        return {
            "inventory": inventory_record(ids),
            "fields": [{"name": k} for k in sorted(set.union(*(set(r) for r in rows)))],
        }, rows
    if config.get("kind") == "permit_detail":
        rows = []
        for permit in keys:
            import re

            if not re.fullmatch(r"\d{5}-\d{5}-\d{5}", permit):
                raise ValueError("invalid permit in source inventory")
            checkpoint = run / ".permits" / (permit + ".json")
            if not checkpoint.exists() and (
                inbox := os.environ.get("OPENPALI_PERMIT_EXPORTS")
            ):
                supplied = Path(inbox) / run.name / (permit + ".json")
                if supplied.is_file():
                    original = supplied.read_bytes()
                    envelope = json.loads(original)
                    captured = datetime.fromisoformat(envelope["captured_at"])
                    if (
                        captured.tzinfo is None
                        or captured.astimezone(timezone.utc).date().isoformat()
                        != run.name
                    ):
                        raise ValueError("permit export outside snapshot day")
                    extracted = extract(envelope["dom"], permit)
                    raw_export = run / ".rendered" / (permit + ".json.gz")
                    if not raw_export.exists():
                        write(raw_export, gzip.compress(original, mtime=0))
                    elif gzip.decompress(raw_export.read_bytes()) != original:
                        raise ValueError("rendered export changed within run")
                    write(checkpoint, encode(extracted))
            if not checkpoint.exists():
                raise FileNotFoundError("missing date-qualified rendered permit export")
            rows.append(json.loads(checkpoint.read_bytes()))
        require_inventory(keys, [r["permit"] for r in rows])
        return {
            "fields": [{"name": k} for k in sorted(rows[0])],
            "inventory": inventory_record(keys),
        }, rows
    raise ValueError(f"no collector for {source['id']}")


class CollectionFailure(RuntimeError):
    def __init__(self, entries):
        self.entries = entries
        self.failed = [sid for sid, m in entries.items() if m["status"] != "complete"]
        super().__init__("collection failed: " + ", ".join(self.failed))


def collect(run, client, indexed=None):
    indexed = sources() if indexed is None else indexed
    run.mkdir(parents=True, exist_ok=True)
    entries = {}
    for source in indexed:
        sid = source["id"]
        folder = run / sid
        try:
            if not folder.exists():
                started = now()
                layer, rows = fetch(client, source, run)
                body = encode(rows)
                meta = {
                    "source_id": sid,
                    "status": "complete",
                    "rows": len(rows),
                    "rows_sha256": digest(body),
                    "inventory": layer["inventory"],
                    "schema_sha256": digest(encode(layer)),
                    "ingested_at": started,
                    "finished_at": now(),
                }
                with tempfile.TemporaryDirectory(dir=run) as tmp:
                    staged = Path(tmp) / sid
                    write(staged / "rows.json.gz", gzip.compress(body, mtime=0))
                    write(staged / "layer.json", encode(layer))
                    write(staged / "manifest.json", encode(meta))
                    os.rename(staged, folder)
            rows_at(folder)
            entries[sid] = json.loads((folder / "manifest.json").read_bytes())
            if (
                digest((folder / "layer.json").read_bytes())
                != entries[sid]["schema_sha256"]
            ):
                raise ValueError("layer checksum mismatch")
        except Exception as error:
            # Avoid logging query strings, permit-page content or raw row values.
            status = getattr(getattr(error, "response", None), "status_code", None)
            entries[sid] = {
                "status": "failed",
                "error": type(error).__name__,
                "http_status": status,
            }
        print(
            sid,
            entries[sid]["status"],
            entries[sid].get("rows", entries[sid].get("http_status")),
            flush=True,
        )
    failed = [k for k, v in entries.items() if v["status"] != "complete"]
    manifest = {
        "day": run.name,
        "sources": entries,
        "finished_at": now(),
        "complete": not failed,
    }
    write(run / "attempts" / (now().replace(":", "-") + ".json"), encode(manifest))
    if failed:
        raise CollectionFailure(entries)
    if not (run / "manifest.json").exists():
        write(run / "manifest.json", encode(manifest))
    return entries
