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
