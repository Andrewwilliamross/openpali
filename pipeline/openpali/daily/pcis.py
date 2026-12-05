"""Read the public report by section heading and column position, dropping people at extraction."""

import re
from datetime import datetime


SECTIONS = {
    "Permit Application Status History": ("history", 3, 1),
    "Permit Application Clearance Information": ("clearances", 4, 2),
    "Inspection Request History": ("inspections", 4, 1),
}


def extract(doc, permit):
    if not re.fullmatch(r"\d{5}-\d{5}-\d{5}", permit):
        raise ValueError("invalid permit identity")
    fields = {
        r[0].strip().rstrip(":"): r[1].strip() for r in doc["detail"] if len(r) == 2
    }
    if fields.get("Application / Permit") != permit:
        raise ValueError("permit detail identity mismatch")
    out = {"permit": permit}
    for section in doc["sections"]:
        heading = section["heading"].strip()
        if heading not in SECTIONS:
            continue
        key, width, date_col = SECTIONS[heading]
        if key in out:
            raise ValueError("duplicate permit detail section")
        out[key] = []
        for cells in section["rows"]:
            if len(cells) == 1 and (
                "no record" in cells[0].lower() or cells[0].strip() == heading
            ):
                continue
            if len(cells) != width:
                raise ValueError(f"changed columns in {heading}")
            values = list(cells[:-1])
            values[date_col] = (
                datetime.strptime(values[date_col].strip(), "%m/%d/%Y")
                .date()
                .isoformat()
            )
            out[key].append(values)
    if set(out) != {"permit", "history", "clearances", "inspections"}:
        raise ValueError("missing permit detail section")
    return out
