import json
import pytest
from openpali.daily.ingest import SCHEMAS, SchemaError, validate
from openpali.daily.collect import sources
from test_daily_collection import EXAMPLES


def test_all_sources_versioned():
    assert {s["id"] for s in sources()} == set(SCHEMAS)
    assert all(s["version"] == 1 for s in SCHEMAS.values())


def test_changed_project_shape_and_real_value_of_wrong_type():
    sid = "malibu_palisades_rebuild_points_with_times"
    rows = json.loads((EXAMPLES / "malibu.json").read_bytes())
    layer = {"fields": [{"name": k} for k in rows[0]]}
    validate(sid, layer, rows)
    with pytest.raises(SchemaError, match="upstream fields"):
        validate(sid, {"fields": layer["fields"][1:]}, rows)
    rows[0]["daysToDecision"] = rows[0]["projectNumber"]
    with pytest.raises(SchemaError, match="daysToDecision"):
        validate(sid, layer, rows)
