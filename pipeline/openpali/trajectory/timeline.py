"""Point-in-time rebuild paths derived entirely from the dated, cleaned lot layer."""

import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

from .permits import primary_permit
from .stages import MARKER_STAGE, PASSED, stage_ladder
from openpali.daily.storage import encode, write

OUT = Path("data/out/trajectory")
DETAIL_STAGES = {
    "Submitted": "applied",
    "Plan Check Approved": "plans_approved",
    "Issued": "issued",
}


def build(clean_path):
    data = json.loads(gzip.decompress(clean_path.read_bytes()))
    cutoff = data["data_through"]
    for h in data["homes"]:
        primary = primary_permit(h["permits"])
        evidence = defaultdict(list)
        for stage, when, _ in h.pop("regional_evidence"):
            evidence[stage].append(when)
        events, companions = [], []
        for p in h.pop("permits"):
            is_main = p is primary
            if is_main:
                for stage, k in (
                    ("applied", "submitted"),
                    ("plans_approved", "approved"),
                    ("issued", "issued"),
                    ("occupancy", "occupancy"),
                ):
                    evidence[stage].append(p[k])
                for status, when in p["history"]:
                    if status in DETAIL_STAGES:
                        evidence[DETAIL_STAGES[status]].append(when)
            else:
                companions.append({k: p[k] for k in ("kind", "issued", "submitted")})
            for when, kind, result in sorted(set(map(tuple, p["events"]))):
                events.append((when, "primary" if is_main else p["kind"], kind, result))
                if is_main and kind in MARKER_STAGE and result in PASSED:
                    evidence[MARKER_STAGE[kind]].append(when)
        h.update(
            permit=primary,
            events=sorted(events),
            companions=companions,
            reached=stage_ladder(evidence),
            sold_after_fire=[],
            assessor_checked=False,
        )
        if any(d and d > cutoff for d in h["reached"].values()):
            raise ValueError("stage dated after forecast cutoff")
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cleaned", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    write(args.output, gzip.compress(encode(build(args.cleaned)), mtime=0))


if __name__ == "__main__":
    main()
