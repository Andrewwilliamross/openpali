import json
from datetime import date
from openpali.trajectory.dates import from_ms, from_iso, observed, from_usace
from openpali.trajectory.permits import is_primary
from openpali.trajectory.matching import Lots
from openpali.trajectory.stages import stage_ladder
from openpali.daily.pcis import extract
from test_daily_collection import EXAMPLES

DATA = json.loads((EXAMPLES / "lot.json").read_bytes())


def test_lot_match_and_primary():
    house, grading = DATA["ladbs_wf_permits_tbl"]
    lots = Lots(DATA["lacounty_debris_parcels"])
    assert (
        lots.match(house["APN"], None)
        == lots.match(None, house["ADDRESS"])
        == "4409004001"
    )
    assert is_primary(house) and not is_primary(grading)


def test_real_dates_and_censored_ladder():
    house = DATA["ladbs_wf_permits_tbl"][0]
    row = extract(
        json.loads((EXAMPLES / "permit-detail.json").read_bytes()), house["PERMIT"]
    )
    submitted = row["history"][0][1]
    assert from_ms(house["SUBMIT_DATE"]) == from_iso(submitted) == date(2025, 7, 23)
    assert observed(house["SUBMIT_DATE"], from_ms, date(2025, 7, 22)) is None
    assert from_usace(
        DATA["lacounty_debris_parcels"][1]["FSO_PKG_APPROVED_USACE"]
    ) == date(2025, 3, 22)
    issued = row["history"][-1][1]
    reached = stage_ladder({"applied": [submitted], "issued": [issued]})
    assert reached["applied"] == submitted and reached["plans_approved"] == issued
    assert reached["foundation"] is None
