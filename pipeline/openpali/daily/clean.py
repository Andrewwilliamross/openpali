"""Normalize verified source rows into a private, dated, reproducible lot-level evidence layer."""

from scipy.spatial import cKDTree

from openpali.trajectory.dates import from_iso, from_ms, from_usace, observed
from openpali.trajectory.matching import Lots, parcel_key
from openpali.trajectory.permits import companion_kind, is_primary
from .storage import rows_at


def positive(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def clean(inputs, cutoff, *, malibu_observed):
    counts, rates = {}, {}

    def read(sid):
        rows = rows_at(inputs[sid])
        counts[sid] = len(rows)
        return rows

    def day(value, parser=from_ms):
        return observed(value, parser, cutoff)

    def rate(label, matched, total):
        rates[label] = {
            "matched": matched,
            "total": total,
            "rate": matched / total if total else None,
        }

    parcels = read("lacounty_debris_parcels")
    lots = Lots(
        r
        for r in parcels
        if r.get("USETYPE") == "Residential"
        and str(r.get("DAMAGE")).startswith("Destroyed")
    )
    bluff = {
        parcel_key(r.get("bpp")): r.get("blufftype")
        for r in read("dcp_coastal_and_canyon_bluff_parcels")
    }
    homes = {}
    for ain, r in sorted(lots.parcels.items()):
        coords = [
            float(r[k]) if r.get(k) else None for k in ("CENTER_LAT", "CENTER_LON")
        ]
        lot = {
            k: positive(r.get(src))
            for k, src in (
                ("prefire_sqft", "SQFTMAIN1"),
                ("year_built", "YEARBUILT1"),
                ("units", "TOTAL_UNITS"),
                ("land_value", "ROLL_LANDVALUE"),
                ("improvement_value", "ROLL_IMPVALUE"),
                ("lot_area", "Shape__Area"),
            )
        }
        lot.update(
            homeowner_exemption=bool(positive(r.get("ROLL_HOMEOWNERSEXEMP"))),
            mail_at_site=bool(r.get("MAILADDRESS"))
            and r.get("MAILADDRESS") == r.get("SITUSADDRESS"),
            bluff=bluff.get(ain),
            roe=r.get("ROE_STATUS"),
            structure=r.get("STRUCTURECATEGORY"),
            geohazard_zone=None,
            prior_geology_reports=None,
        )
        homes[ain] = {
            "ain": ain,
            "jurisdiction": r["LCITY"],
            "lat": coords[0],
            "lon": coords[1],
            "lot": lot,
            "cleared": day(r.get("FSO_PKG_APPROVED_USACE"), from_usace),
            "permits": [],
            "public_works": [],
            "street_use": [],
            "regional_evidence": [],
        }

    permits, src = {}, read("ladbs_wf_permits_tbl")
    matched = 0
    for r in src:
        ain = lots.match(r.get("APN"), r.get("ADDRESS"))
        if ain is None:
            continue
        matched += 1
        submitted = day(r.get("SUBMIT_DATE"))
        if not submitted:
            continue
        num = r["PERMIT"]
        p = {
            "number": num,
            "submitted": submitted,
            "approved": day(r.get("PC_APPROVED_DATE")),
            "issued": day(r.get("ISSUE_DATE")),
            "occupancy": day(r.get("COFO_DATE")),
            "corrections": day(r.get("CORRECTIONS_ISSUED_DATE")),
            "primary": is_primary(r),
            "kind": companion_kind(r),
            "use": r.get("ZONE_USE_DESC"),
            "office": r.get("OFFICE"),
            "eligibility": r.get("ELIGIBILITY_DETAIL"),
            "events": [],
            "history": [],
        }
        if num in permits:
            raise ValueError("duplicate matched permit number")
        homes[ain]["permits"].append(p)
        permits[num] = p
    rate("permits_to_destroyed_lots", matched, len(src))
    inspections = read("ladbs_inspections_history")
    matched = 0
    for r in inspections:
        permit = permits.get(r["permit"].replace(" ", "-"))
        when = day(r.get("inspection_date"), from_iso)
        if permit is not None and when:
            permit["events"].append(
                [when, r.get("inspection") or "", r.get("inspection_result") or ""]
            )
            matched += 1
    rate("dated_inspections_to_permits", matched, len(inspections))
    for source in (
        "ladbs_permits_submitted_open_data",
        "ladbs_permits_issued_open_data",
    ):
        for r in read(source):
            p = permits.get(r["permit_nbr"])
            if p is None or not day(
                r.get("issue_date" if "issued" in source else "submitted_date"),
                from_iso,
            ):
                continue
            p.update(
                {
                    k: positive(r.get(v))
                    for k, v in (
                        ("sqft", "square_footage"),
                        ("valuation", "valuation"),
                        ("height", "height"),
                    )
                }
            )
            p.update(
                construction=r.get("construction"),
                review_track=r.get("business_unit"),
                zone=r.get("zone"),
                hillside=r.get("hl") == "YES",
            )
    for r in read("ladbs_certificates_of_occupancy_open_data"):
        p = permits.get(r["pcis_permit"])
        if p is not None and (when := day(r.get("cofo_issue_date"), from_iso)):
            p["occupancy"] = min(filter(None, (p["occupancy"], when)))
    if "ladbs_permit_detail_page" in inputs:
        for r in read("ladbs_permit_detail_page"):
            if (p := permits.get(r["permit"])) is not None:
                p["history"] = [
                    [status, d] for status, d in r["history"] if day(d, from_iso)
                ]
                p["clearances"] = [
                    item for item in r["clearances"] if day(item[2], from_iso)
                ]
                p["events"].extend(
                    [d, kind, status]
                    for kind, d, status in r["inspections"]
                    if day(d, from_iso)
                )

    works = {
        "S": "sewer_permit",
        "SFC": "sewer_charge",
        "A": "sidewalk_driveway",
        "U": "utility_excavation",
        "E": "excavation",
    }
    for sid, col, date_field, parser, target in (
        (
            "socrata_boe_permit_information",
            "location",
            "permitissuedate",
            from_iso,
            "public_works",
        ),
        (
            "lahub_wfr_bss_material_permits",
            "Location",
            "StartDate",
            from_ms,
            "street_use",
        ),
    ):
        src = read(sid)
        matched = 0
        for r in src:
            ain = lots.match(None, r.get(col))
            when = day(r.get(date_field), parser)
            if (
                ain
                and when
                and (target == "street_use" or r.get("permittype") in works)
            ):
                homes[ain][target].append([when, works.get(r.get("permittype"))])
                matched += 1
        rate(target + "_address_matches", matched, len(src))

    for r in read("lacounty_epicla_fire_cases"):
        h = homes.get(parcel_key(r.get("MAIN_AIN")))
        if (
            h
            and h["jurisdiction"] == "Unincorporated"
            and r.get("MODULENAME") == "PermitManagement"
            and r.get("WORKCLASS_NAME") in {"New", "Rebuild"}
            and r.get("STRUCT_TYPE_DISP")
            in {"SFR - Single Family Residence", "MFR - Multi Family Residence"}
        ):
            for stage, key in (("applied", "APPLY_DATE"), ("issued", "ISSUANCE_DATE")):
                if when := day(r.get(key)):
                    h["regional_evidence"].append([stage, when, "dated_case"])

    projects = read("malibu_palisades_rebuild_points_with_times")
    coastal = [
        h
        for h in homes.values()
        if h["jurisdiction"] == "Malibu" and h["lat"] and h["lon"]
    ]
    matched = 0
    if coastal:
        tree = cKDTree([[h["lon"] * 92000, h["lat"] * 111000] for h in coastal])
        for r in projects:
            if not r.get("lng") or not r.get("lat"):
                continue
            distance, index = tree.query(
                [float(r["lng"]) * 92000, float(r["lat"]) * 111000]
            )
            if distance <= 40:
                matched += 1
                stage = {"PermitIssued": "issued", "BuildingComplete": "finals"}.get(
                    r["type"], "applied"
                )
                coastal[index]["regional_evidence"].append(
                    [stage, malibu_observed, "observed_by"]
                )
    rate("malibu_projects_within_40m", matched, len(projects))
    for h in homes.values():
        h["permits"].sort(key=lambda p: p["number"])
    return {
        "data_through": cutoff.isoformat(),
        "homes": list(homes.values()),
        "counts": counts,
        "matches": rates,
    }
