import json
from pathlib import Path

import httpx
import pytest

from openpali.daily.collect import Client, collect, require_inventory, sources
from openpali.daily.pcis import extract
from openpali.daily.storage import rows_at

EXAMPLES = Path(__file__).parent / "fixtures/daily"


def test_permit_sections_and_privacy():
    doc = json.loads((EXAMPLES / "permit-detail.json").read_bytes())
    row = extract(doc, "25010-10000-03188")
    assert row["history"][0] == ["Submitted", "2025-07-23"]
    assert len(row["clearances"]) == 9 and len(row["inspections"]) == 34
    assert all(len(r) == 3 for r in row["inspections"] + row["clearances"])
    with pytest.raises(ValueError, match="missing"):
        extract({**doc, "sections": doc["sections"][:-1]}, row["permit"])


def test_resume_and_reject_duplicate_or_missing(tmp_path):
    projects = json.loads((EXAMPLES / "malibu.json").read_bytes())
    ids = [r["projectNumber"] for r in projects]
    for got in (ids[:1], ids[:1] * 2):
        with pytest.raises(ValueError):
            require_inventory(ids, got)
    source = next(s for s in sources() if s["snapshot"].get("kind") == "json_list")
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=projects))
    ) as http:
        collect(tmp_path, Client(http, 0), [source])
    collect(tmp_path, None, [source])
    assert len(list((tmp_path / "attempts").iterdir())) == 2
    assert rows_at(tmp_path / source["id"]) == projects


def test_rendered_export_requires_matching_capture_day(tmp_path, monkeypatch):
    import gzip
    from openpali.daily.collect import fetch
    from openpali.daily.storage import digest, encode, write
    from openpali.daily.ingest import validate

    doc = json.loads((EXAMPLES / "permit-detail.json").read_bytes())
    permit = doc["detail"][0][1]
    src = next(s for s in sources() if s["snapshot"].get("kind") == "permit_detail")
    parent = src["snapshot"]["keys_from"]
    run = tmp_path / "2026-09-25"
    body = encode([json.loads((EXAMPLES / "lot.json").read_bytes())[parent][0]])
    write(run / parent / "rows.json.gz", gzip.compress(body))
    write(
        run / parent / "manifest.json",
        encode({"rows": 1, "status": "complete", "rows_sha256": digest(body)}),
    )
    inbox = tmp_path / "exports"
    monkeypatch.setenv("OPENPALI_PERMIT_EXPORTS", str(inbox))
    with pytest.raises(FileNotFoundError):
        fetch(None, src, run)
    path = inbox / run.name / (permit + ".json")
    write(path, encode({"dom": doc, "captured_at": "2026-09-24T20:38:00+00:00"}))
    with pytest.raises(ValueError, match="outside snapshot day"):
        fetch(None, src, run)
    write(
        path,
        encode({"dom": doc, "captured_at": "2026-09-24T20:38:00-07:00"}),
        replace=True,
    )
    layer, rows = fetch(None, src, run)
    validate(src["id"], layer, rows)
    assert rows == [extract(doc, permit)]


def test_socrata_independently_freezes_ids_and_checks_count():
    from openpali.daily.collect import socrata

    rows = json.loads((EXAMPLES / "inspections.json").read_bytes())
    src = next(s for s in sources() if s["id"] == "ladbs_inspections_history")
    payloads = list(rows)

    def respond(req):
        if "/api/views/" in req.url.path:
            return httpx.Response(200, json={"rowsUpdatedAt": 0, "columns": []})
        select = req.url.params["$select"]
        if select.startswith("count("):
            return httpx.Response(200, json=[{"n": str(len(rows))}])
        if select.startswith(":id"):
            return httpx.Response(
                200, json=[{"openpali_row_id": r["openpali_row_id"]} for r in rows]
            )
        return httpx.Response(200, json=payloads)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        meta, fetched = socrata(Client(http, 0), src, ["25010-10000-03188"])
        assert len(fetched) == meta["inventory"]["count"] == 2
        payloads[1] = payloads[0]
        with pytest.raises(ValueError, match="identities"):
            socrata(Client(http, 0), src, ["25010-10000-03188"])
