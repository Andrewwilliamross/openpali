PRIMARY_USES = {"Dwelling - Single Family", "Duplex", "Condo-Single Family"}


def is_primary(row: dict) -> bool:
    return (
        row.get("PERMIT_TYPE") == "Bldg-New"
        and row.get("PALISADES_WF_REBUILD") == "Rebuild"
        and row.get("ZONE_USE_DESC") in PRIMARY_USES
    )


def companion_kind(row: dict) -> str:
    kind, sub = row.get("PERMIT_TYPE") or "", (row.get("WORK_DESC") or "").lower()
    if kind == "Grading":
        return "grading"
    if kind == "Swimming-Pool/Spa":
        return "pool"
    if kind == "Fire Sprinkler":
        return "sprinkler"
    if kind.endswith("Demolition"):
        return "demolition"
    if kind.startswith("Nonbldg"):
        return (
            "retaining_wall"
            if "retain" in sub
            else "shoring"
            if "shor" in sub
            else "site_structure"
        )
    if kind == "Bldg-New":
        return "second_building"
    if kind in ("Plumbing", "Electrical", "HVAC", "Elevator"):
        return "trade"
    return "other"


def primary_permit(rows):
    eligible = (p for p in rows if p["primary"] and p["submitted"])
    return min(eligible, key=lambda p: (p["submitted"], p["number"]), default=None)
