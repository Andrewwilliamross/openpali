PASSED = {"Approved", "Conditional Approval", "Partial Approval"}

STAGES = [
    "lot",
    "applied",
    "plans_approved",
    "issued",
    "foundation",
    "framing",
    "rough_in",
    "close_in",
    "finals",
    "occupancy",
]

# Inspection types whose first passed result marks a construction stage. Chosen
# from the observed order of first approvals on Palisades rebuilds, not from the
# type's name: under-slab plumbing, sewer and grounding inspections carry
# "rough" or "final" sounding names but happen at foundation time, so they are
# left out as stage markers and used only as activity.
STAGE_MARKERS = {
    "foundation": {
        "Footing/Foundation/Slab",
        "Excavation/Setback/Form/Re-Bar",
        "Piling/Pier/Caisson",
    },
    "framing": {
        "Floor/Roof Diaphrgm/Shear Wall",
        "Wood Frame",
        "Deputy Wood Construction",
        "Structural Steel Frame",
        "Light Gage Steel Frame",
    },
    "rough_in": {
        "ELECTRICAL-Rough",
        "HVAC-Rough",
        "BUILDING-Rough-Frame",
        "Rough-Elec/Plmb/HVAC",
        "Green Building Rough",
        "Verify Sprinkler Sign Off",
    },
    "close_in": {
        "Insulation",
        "Drywall Nailing",
        "Interior/Exterior Lathing",
        "Shower Pan",
    },
    "finals": {
        "ELECTRICAL-Final",
        "Service/Power Release",
        "PLUMBING-Final",
        "HVAC-Final",
        "Green Building Final",
        "Smoke Detectors",
        "Final",
    },
}
MARKER_STAGE = {name: stage for stage, names in STAGE_MARKERS.items() for name in names}


def stage_ladder(evidence):
    reached = {}
    earliest = None
    for stage in reversed(STAGES[1:]):
        dates = [day for day in evidence.get(stage, ()) if day]
        if dates:
            earliest = min(dates + ([earliest] if earliest else []))
        reached[stage] = earliest
    return reached
