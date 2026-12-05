from datetime import date
import json
import pytest

from openpali.daily.storage import encode
from openpali.daily.vintage import prepare
from openpali.trajectory.model import Homes
from test_daily_collection import EXAMPLES
from openpali.daily.pcis import extract


def test_snapshot_cannot_travel_back_in_time(tmp_path):
    raw = json.loads((EXAMPLES / "permit-detail.json").read_bytes())
    permit = extract(raw, raw["detail"][0][1])
    dt = permit["history"][0][1]
    (tmp_path / "manifest.json").write_bytes(
        encode({"finished_at": dt + "T12:00:00+00:00"})
    )
    with pytest.raises(ValueError, match="outside snapshot day"):
        prepare({"ladbs_permit_detail_page": tmp_path}, date(2025, 7, 22), tmp_path)


def test_event_after_weekly_endpoint_enters_next_week():
    h = Homes.__new__(Homes)
    h.origin = date(2025, 1, 7)
    submitted = date(2025, 7, 23)
    assert h.week(submitted) == 29 and h.week(date(2025, 7, 22)) == 28


def test_replay_pins_last_observed_source_and_excludes_later_updates(tmp_path):
    from openpali.daily.vintage import archived
    from pathlib import Path
    import json

    sid = "malibu_palisades_rebuild_points_with_times"
    for doc in json.loads((EXAMPLES / "malibu-manifests.json").read_bytes()):
        folder = tmp_path / sid / Path(doc["path"]).name
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_bytes(encode(doc))
    pinned = archived(tmp_path, date(2026, 11, 22))
    assert json.loads((pinned[sid] / "manifest.json").read_bytes())[
        "finished_at"
    ].startswith("2026-11-21")
