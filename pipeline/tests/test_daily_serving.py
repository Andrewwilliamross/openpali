import gzip
import json
import pytest
from fastapi.testclient import TestClient

from openpali.api.app import app
from openpali.daily.publish import publish
from openpali.trajectory.model import Homes, forecast
from test_daily_collection import EXAMPLES


def test_release_retry_integrity_and_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENPALI_DAILY_STATE", str(tmp_path))
    d = json.loads(gzip.decompress((EXAMPLES / "nov21-lots.json.gz").read_bytes()))
    d.update(counts={}, matches={}, inputs={})
    f = forecast(Homes(d))
    from openpali.daily.storage import digest, encode

    f.update(model="weekly-stage-transition-v1", cleaned_sha256=digest(encode(d)))

    def release():
        return publish(tmp_path / "public", "replay", f, d)

    manifest = release()
    assert release() == manifest
    api = TestClient(app)
    base = "/v1/trajectory/replay/"
    assert api.get(base + "current").json() == manifest
    assert api.get(base + f["as_of"] + "/forecast").json() == f
    assert api.get(base + f["as_of"] + "/scorecard").json()["lots"] == len(d["homes"])
    assert api.get("/v1/trajectory/health").status_code == 503
    f["homes"].pop()
    with pytest.raises(ValueError, match="inventory"):
        release()


def test_live_release_scores_partial_forecast_when_horizon_matures(tmp_path):
    first, second = json.loads(
        gzip.decompress((EXAMPLES / "two-vintages.json.gz").read_bytes())
    )
    publish(tmp_path, "partial", *first)
    publish(tmp_path, "live", *second)
    card = json.loads(
        (tmp_path / "live" / second[0]["as_of"] / "scorecard.json").read_bytes()
    )
    (evaluation,) = card["scores"]
    assert evaluation["forecast_channel"] == "partial"
    assert evaluation["forecast_day"] == first[0]["as_of"]
    metrics = evaluation["horizons_weeks"]["1"]["by_stage"]
    row = next(
        r for r in metrics if r["jurisdiction"] == "all" and r["stage"] == "foundation"
    )
    assert (
        row["n"] == 1 and row["brier"] == (row["mean_predicted"] - row["reached"]) ** 2
    )
