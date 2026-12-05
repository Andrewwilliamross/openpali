import re
from collections import defaultdict


def street_key(address) -> str:
    """'224 N Aderno Way' and '224 ADERNO WAY' are the same lot."""
    return re.sub(
        r"\s+",
        " ",
        re.sub(r"^(\d+)\s+[NSEW]\s+", r"\1 ", str(address or "").upper().strip()),
    )


SUFFIXES = {
    "AVENUE": "AVE",
    "STREET": "ST",
    "DRIVE": "DR",
    "ROAD": "RD",
    "PLACE": "PL",
    "BOULEVARD": "BLVD",
    "LANE": "LN",
    "COURT": "CT",
    "TERRACE": "TER",
    "HIGHWAY": "HWY",
    "TRAIL": "TRL",
    "CIRCLE": "CIR",
}


def address_key(address) -> str:
    """Looser than ``street_key``: also folds 'AVENUE' into 'AVE'. For sources that carry only a typed address."""
    words = re.sub(r"[^A-Z0-9 ]", " ", str(address or "").upper()).split()
    if len(words) < 2 or not words[0].isdigit():
        return ""
    if words[1] in ("N", "S", "E", "W") and len(words) > 2:
        words.pop(1)
    return " ".join(SUFFIXES.get(w, w) for w in words)


def parcel_key(value):
    key = str(value or "").strip().replace("-", "")
    return key if len(key) == 10 and key.isdigit() else None


class Lots:
    def __init__(self, parcels):
        self.parcels = {}
        self.addresses = defaultdict(set)
        for row in parcels:
            ain = parcel_key(row["AIN"])
            if not ain or ain in self.parcels:
                raise ValueError("duplicate or invalid residential AIN")
            self.parcels[ain] = row
            if address := address_key(row.get("SITUSADDRESS")):
                self.addresses[address].add(ain)

    def match(self, apn, address):
        ain = parcel_key(apn)
        if ain:
            return ain if ain in self.parcels else None
        candidates = self.addresses.get(address_key(address), set())
        return next(iter(candidates)) if len(candidates) == 1 else None
