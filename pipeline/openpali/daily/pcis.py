"""Read the public report by section heading and column position, dropping people at extraction."""

import re
from datetime import datetime
from html.parser import HTMLParser


SECTIONS = {
    "Permit Application Status History": ("history", 3, 1),
    "Permit Application Clearance Information": ("clearances", 4, 2),
    "Inspection Request History": ("inspections", 4, 1),
}


class ReportHTML(HTMLParser):
    """Recover the same cells as a browser DOM export. Heading text selects the table."""

    def __init__(self):
        super().__init__()
        self.doc = {"detail": [], "sections": []}
        self.rows = self.doc["detail"]
        self.cell = self.row = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in {"td", "th"}:
            self.cell = []

    def handle_data(self, data):
        heading = data.strip().rstrip(":")
        if heading in SECTIONS or heading in {
            "Contact Information",
            "Inspector Information",
            "Pending Inspections",
        }:
            self.rows = []
            self.doc["sections"].append({"heading": heading, "rows": self.rows})
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.row is not None and self.cell is not None:
            self.row.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row:
            self.rows.append(self.row)
            self.row = None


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
