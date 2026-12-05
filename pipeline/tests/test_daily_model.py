import gzip
import json

from openpali.daily.evaluate import score
from openpali.trajectory.model import Homes, forecast
from test_daily_collection import EXAMPLES


def test_weekly_forecast_on_november_lots():
    data = json.loads(gzip.decompress((EXAMPLES / "nov21-lots.json.gz").read_bytes()))
    homes = Homes(data)
    result = forecast(homes)
    assert len(result["homes"]) == len(data["homes"])
    assert {r["jurisdiction"] for r in result["homes"]} == {
        "Los Angeles",
        "Malibu",
        "Unincorporated",
    }
    assert result["as_of"] == data["data_through"]
    assert score(result, data)["horizons_weeks"] == {}
    for row in result["homes"]:
        for target in row["remaining"].values():
            assert (
                0
                <= target["chance_within_1_weeks"]
                <= target["chance_within_104_weeks"]
                <= 1
            )
