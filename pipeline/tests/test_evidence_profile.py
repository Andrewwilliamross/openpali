"""Exercise offline probes using the checked-in public permit sample."""

import gzip
import json
from pathlib import Path

import pytest

from openpali.daily.storage import digest, encode
from openpali.benchmarks.profile_evidence import changes, inventory, scan

EXAMPLES = Path(__file__).parent / "fixtures/daily"


def test_signed_group_changes_and_read_parity(tmp_path):
    rows = json.loads((EXAMPLES / "lot.json").read_bytes())["ladbs_wf_permits_tbl"]
    before, after = ({r["PERMIT"]: r} for r in rows)
    diff = changes(before, after)
    assert (diff["appeared"], diff["absent"], diff["changed_group"]) == (1, 1, 0)
    assert changes(before, before)["identical"] == 1

    body = encode(rows)
    (tmp_path / "rows.json.gz").write_bytes(gzip.compress(body))
    (tmp_path / "manifest.json").write_bytes(
        encode({"status": "complete", "rows": len(rows), "rows_sha256": digest(body)})
    )
    result = scan(tmp_path, inventory(tmp_path), 1)
    assert result["groups"] == result["rows"] == 2
    (tmp_path / "rows.json.gz").write_bytes(gzip.compress(encode(rows[:1])))
    with pytest.raises(ValueError, match="integrity"):
        inventory(tmp_path)
