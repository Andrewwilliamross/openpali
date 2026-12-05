"""Build one dated timeline per destroyed residential lot from the archived raw snapshots.

Every lot in the County's Palisades parcel list with a destroyed residential
structure gets a record, whether or not anything has been filed on it. For City
of Los Angeles lots the record carries the primary rebuild permit, every other
permit on the lot, and every inspection event on any of those permits.

Stages form a ladder. The date for a stage is the earliest date on which the
record shows the home at that stage *or any later one*, so records that arrive
out of order (an approved framing inspection with no foundation approval on
file) still yield consistent, non-decreasing dates.

Run from the repo root:
  pipeline/.venv/bin/python -m openpali.trajectory.timeline      (with PYTHONPATH=pipeline)
"""

from __future__ import annotations

import gzip
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

SNAPSHOTS = Path("data/raw/snapshots")
OUT = Path("data/out/trajectory")
from .dates import FIRE, from_iso, from_ms, from_usace, from_usace_or_slash
from .matching import address_key, parcel_key, street_key
from .permits import is_primary, companion_kind
from .stages import MARKER_STAGE, PASSED, STAGES, stage_ladder


def load(source_id: str) -> tuple[list[dict], str]:
    run = sorted((SNAPSHOTS / source_id).glob("*/rows.json.gz"))[-1]
    return json.loads(gzip.decompress(run.read_bytes())), run.parent.name


def number(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


GEOHAZARD_LIST = Path("data/research/source-map/primary-docs/pgraz.txt")


SEWER_KINDS = {"S": "sewer_permit", "SFC": "sewer_charge", "A": "sidewalk_driveway", "U": "utility_excavation",
               "E": "excavation"}


def street_records() -> tuple[dict, dict]:
    """Public-works permits and street-use permits, grouped by typed address.

    Neither source carries a parcel number, and the public-works set is citywide,
    so a same-numbered address on a same-named street elsewhere in the city would
    be attached to the wrong lot.
    """
    works: dict[str, list] = defaultdict(list)
    for row in load("socrata_boe_permit_information")[0]:
        kind, day = SEWER_KINDS.get(row.get("permittype")), from_iso(row.get("permitissuedate"))
        if kind and day and (key := address_key(row.get("location"))):
            works[key].append((day, kind))
    street_use: dict[str, list] = defaultdict(list)
    for row in load("lahub_wfr_bss_material_permits")[0]:
        start, end = from_ms(row.get("StartDate")), from_ms(row.get("EndDate"))
        if start and start >= FIRE and (key := address_key(row.get("Location"))):
            material = (re.search(r"Material:\s*(.+?)\s*(?:Width|$)", row.get("Description") or "", re.S) or [None, None])[1]
            street_use[key].append((start, end, material))
    return works, street_use


def geohazard_zones() -> dict[str, tuple[str, bool]]:
    """LADBS list (v. 2/24/2025) of addresses that need geology or soils reports approved before a permit."""
    if not GEOHAZARD_LIST.exists():
        return {}
    found = re.findall(r"^\s*(\d+ [A-Z0-9 .'/-]+?)\s{2,}(ORANGE|YELLOW)\s+([YN])\s*$", GEOHAZARD_LIST.read_text(), re.M)
    return {street_key(address): (zone.lower(), prior == "Y") for address, zone, prior in found}


def malibu_projects(parcels: list[dict]) -> dict[str, dict]:
    """Malibu publishes rebuild projects as map points with no parcel number or address.

    Each point is given to the nearest Malibu parcel centre within 40 metres; points
    further than that from any parcel are left unmatched rather than guessed.
    """
    from scipy.spatial import cKDTree

    lots = [p for p in parcels if p.get("LCITY") == "Malibu" and number(p.get("CENTER_LAT"))]
    tree = cKDTree([[float(p["CENTER_LON"]) * 92_000, float(p["CENTER_LAT"]) * 111_000] for p in lots])
    matched: dict[str, dict] = {}
    for project in load("malibu_palisades_rebuild_points_with_times")[0]:
        try:
            point = [float(project["lng"]) * 92_000, float(project["lat"]) * 111_000]
        except (TypeError, ValueError):
            continue
        distance, index = tree.query(point)
        if distance <= 40:
            matched.setdefault(lots[index]["AIN"], {
                "case": (project.get("projectNumber") or "").strip(), "stage": project.get("type"),
                "category": (project.get("caseCategory") or "").strip(),
                "planning_approved": (project.get("planningApproved") or "").strip() == "Approved",
                "days_to_planning_decision": project.get("daysToDecision"),
                "days_to_first_response": project.get("daysToFirstResponse"), "match_metres": round(float(distance), 1)})
    return matched


def build() -> dict:
    parcels, parcels_run = load("lacounty_debris_parcels")
    permits, permits_run = load("ladbs_wf_permits_tbl")
    inspections, inspections_run = load("ladbs_inspections_history")
    open_data = {r["permit_nbr"]: r for name in ("ladbs_permits_submitted_open_data", "ladbs_permits_issued_open_data")
                 for r in load(name)[0]}
    bluff = {str(r.get("bpp") or "").replace("-", ""): r.get("blufftype") for r in load("dcp_coastal_and_canyon_bluff_parcels")[0]}
    geohazard = geohazard_zones()
    malibu = malibu_projects(parcels)
    works, street_use = street_records()
    county_cases: dict[str, list[dict]] = defaultdict(list)
    for case in load("lacounty_epicla_fire_cases")[0]:
        county_cases[case.get("MAIN_AIN")].append({
            "case": case.get("CASENUMBER"), "kind": case.get("MODULENAME"), "work": case.get("WORKCLASS_NAME"),
            "structure": case.get("STRUCT_TYPE_DISP"), "status": case.get("STATUS"),
            "progress": case.get("REBUILD_PROGRESS"), "applied": from_ms(case.get("APPLY_DATE")),
            "issued": from_ms(case.get("ISSUANCE_DATE")), "completed": from_ms(case.get("COMPLETE_DATE")),
            "last_inspection": from_ms(case.get("LAST_INSPECTION_DATE")), "valuation": number(case.get("PERMIT_VALUATION"))})
    assessor = {}
    for work in sorted((SNAPSHOTS / "lac_assessor_portal_api").glob("*/work.jsonl")):
        for line in work.read_text().splitlines():
            row = json.loads(line)
            assessor[row["AIN"]] = row

    by_lot: dict[str, list[dict]] = defaultdict(list)
    for row in permits:
        by_lot[parcel_key(row.get("APN"))].append(row)
    events_by_permit: dict[str, list[tuple]] = defaultdict(list)
    for event in inspections:
        day = from_iso(event.get("inspection_date"))
        if day and day >= FIRE:
            events_by_permit[event["permit"].replace(" ", "-")].append(
                (day, event.get("inspection") or "", event.get("inspection_result") or ""))
    data_through = max(day for events in events_by_permit.values() for day, _, result in events
                       if result != "Insp Scheduled")

    homes = []
    for parcel in parcels:
        if parcel.get("USETYPE") != "Residential" or not str(parcel.get("DAMAGE") or "").startswith("Destroyed"):
            continue
        ain = parcel["AIN"]
        lot_permits = [p for p in by_lot.get(ain, []) if from_ms(p.get("SUBMIT_DATE"))]
        primaries = sorted((p for p in lot_permits if is_primary(p)), key=lambda p: from_ms(p["SUBMIT_DATE"]))
        primary = primaries[0] if primaries else None
        evidence: dict[str, list[date]] = defaultdict(list)
        events, companions = [], []
        if primary:
            for stage, field in (("applied", "SUBMIT_DATE"), ("plans_approved", "PC_APPROVED_DATE"),
                                 ("issued", "ISSUE_DATE"), ("occupancy", "COFO_DATE")):
                if day := from_ms(primary.get(field)):
                    evidence[stage].append(day)
        for permit in lot_permits:
            role = "primary" if permit is primary else companion_kind(permit)
            if permit is not primary:
                companions.append({"permit": permit["PERMIT"], "kind": role,
                                   "submitted": from_ms(permit.get("SUBMIT_DATE")),
                                   "issued": from_ms(permit.get("ISSUE_DATE")),
                                   "finished": from_ms(permit.get("COFO_DATE"))})
            for day, kind, result in events_by_permit.get(permit["PERMIT"], []):
                if day > data_through:
                    continue
                events.append((day, role, kind, result))
                if permit is primary and result in PASSED and kind in MARKER_STAGE:
                    evidence[MARKER_STAGE[kind]].append(day)
        reached = stage_ladder(evidence)
        transfers = [from_usace_or_slash(t.get("RecordingDate")) for t in (assessor.get(ain) or {}).get("ownership") or []
                     if t.get("IsReassessed")]
        od = open_data.get(primary["PERMIT"], {}) if primary else {}
        homes.append({
            "ain": ain, "address": parcel.get("SITUSADDRESS"), "jurisdiction": parcel.get("LCITY"),
            "lat": number(parcel.get("CENTER_LAT")), "lon": -number(str(parcel.get("CENTER_LON")).lstrip("-")),
            "lot": {
                "prefire_sqft": number(parcel.get("SQFTMAIN1")), "year_built": number(parcel.get("YEARBUILT1")),
                "units": number(parcel.get("TOTAL_UNITS")), "land_value": number(parcel.get("ROLL_LANDVALUE")),
                "improvement_value": number(parcel.get("ROLL_IMPVALUE")), "lot_area": number(parcel.get("Shape__Area")),
                "homeowner_exemption": number(parcel.get("ROLL_HOMEOWNERSEXEMP")) is not None,
                "mail_at_site": (parcel.get("MAILADDRESS") or "").strip() == (parcel.get("SITUSADDRESS") or "").strip(),
                "bluff": bluff.get(ain), "roe": parcel.get("ROE_STATUS"), "tag": parcel.get("BSD_TAG"),
                "structure": parcel.get("STRUCTURECATEGORY"),
                "geohazard_zone": geohazard.get(street_key(parcel.get("SITUSADDRESS")), (None, None))[0],
                "prior_geology_reports": geohazard.get(street_key(parcel.get("SITUSADDRESS")), (None, None))[1],
            },
            "cleared": from_usace(parcel.get("FSO_PKG_APPROVED_USACE")),
            "sold_after_fire": sorted(d for d in transfers if d and d >= FIRE),
            "assessor_checked": ain in assessor,
            "public_works": sorted(works.get(address_key(parcel.get("SITUSADDRESS")), [])),
            "street_use": sorted(street_use.get(address_key(parcel.get("SITUSADDRESS")), []), key=lambda r: r[0]),
            "permit": None if not primary else {
                "number": primary["PERMIT"], "other_primary_permits": len(primaries) - 1,
                "corrections": from_ms(primary.get("CORRECTIONS_ISSUED_DATE")),
                "office": primary.get("OFFICE"), "eligibility": primary.get("ELIGIBILITY_DETAIL"),
                "use": primary.get("ZONE_USE_DESC"), "status": primary.get("PERMIT_STATUS"),
                "work": primary.get("WORK_DESC"), "sqft": number(od.get("square_footage")),
                "valuation": number(od.get("valuation")), "height": number(od.get("height")),
                "construction": od.get("construction"), "review_track": od.get("business_unit"),
                "zone": od.get("zone"), "hillside": od.get("hl") == "YES",
            },
            "malibu_project": malibu.get(ain),
            "county_cases": county_cases.get(ain, []) if parcel.get("LCITY") == "Unincorporated" else [],
            "companions": companions,
            "events": sorted(events),
            "reached": reached,
        })
    return {"data_through": data_through, "homes": homes,
            "inputs": {"parcels": parcels_run, "permits": permits_run, "inspections": inspections_run,
                       "assessor_parcels": len(assessor)}}


def main() -> None:
    result = build()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "homes.json.gz").write_bytes(gzip.compress(json.dumps(result, default=str, sort_keys=True).encode(), mtime=0))
    homes = result["homes"]
    print("data through", result["data_through"], "| lots", len(homes))
    for stage in STAGES[1:]:
        print(f"  reached {stage:15s}", sum(1 for h in homes if h["reached"][stage]))
    print("  by jurisdiction", {j: sum(1 for h in homes if h["jurisdiction"] == j) for j in {h["jurisdiction"] for h in homes}})
    print("  lots with a cleared date", sum(1 for h in homes if h["cleared"]),
          "| assessor checked", sum(1 for h in homes if h["assessor_checked"]),
          "| sold after fire", sum(1 for h in homes if h["sold_after_fire"]),
          "| unincorporated lots with County cases", sum(1 for h in homes if h["county_cases"]),
          "| Malibu lots with a matched project", sum(1 for h in homes if h["malibu_project"]),
          "| in a geohazard zone", sum(1 for h in homes if h["lot"]["geohazard_zone"]))


if __name__ == "__main__":
    main()
