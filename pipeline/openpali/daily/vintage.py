"""Select and pin only snapshots finished by the forecast date."""

import gzip
import json
from datetime import datetime, timezone

from .clean import clean
from .ingest import SCHEMAS, ingest
from .storage import digest, encode, write


def archived(archive, day):
    selected = {}
    for sid in SCHEMAS:
        candidates = []
        for path in (archive / sid).glob("*/manifest.json"):
            if path.parent.name[:8] > day.strftime("%Y%m%d"):
                continue
            m = json.loads(path.read_bytes())
            if m.get("status") != "complete" or not m.get("finished_at"):
                continue
            finished = datetime.fromisoformat(m["finished_at"]).astimezone(timezone.utc)
            if finished.date() <= day:
                candidates.append((finished, path.parent))
        if candidates:
            selected[sid] = max(candidates)[1]
    if not selected:
        raise ValueError(f"no archived observations on {day}")
    return selected


def replay_inputs(state, archive, day, indexed):
    run = state / "raw" / str(day)
    release = state / "public/replay" / str(day)
    if (release / "manifest.json").is_file():
        from .publish import verify

        verify(release)
        pins = json.loads((release / "scorecard.json").read_bytes())["inputs"]
        selected = {}
        for sid, pin in pins.items():
            candidates = [
                run / sid / "manifest.json",
                *sorted((archive / sid).glob("*/manifest.json")),
            ]
            for path in candidates:
                if not path.is_file():
                    continue
                meta = json.loads(path.read_bytes())
                if (
                    meta["rows_sha256"] == pin["sha256"]
                    and meta["finished_at"] == pin["observed_at"]
                ):
                    selected[sid] = path.parent
                    break
            else:
                raise ValueError(f"{sid}: pinned raw snapshot unavailable for {day}")
        return selected, True
    if run.exists():
        return {
            sid: run / sid for sid in indexed if (run / sid / "manifest.json").is_file()
        }, False
    return archived(archive, day), True


def prepare(inputs, day, state, *, legacy=False):
    pins, validated = {}, {}
    for sid, raw in sorted(inputs.items()):
        meta = json.loads((raw / "manifest.json").read_bytes())
        finished = datetime.fromisoformat(meta["finished_at"]).astimezone(timezone.utc)
        if finished.date() > day or (not legacy and finished.date() != day):
            raise ValueError(f"{sid} outside snapshot day {day}")
        validated[sid] = ingest(
            sid, raw, state / "validated", legacy=legacy and "schema_sha256" not in meta
        )
        pins[sid] = {
            "observed_at": finished.isoformat(),
            "sha256": meta["rows_sha256"],
            "rows": meta["rows"],
            "schema_version": SCHEMAS[sid]["version"],
        }
    cleaned = clean(
        validated,
        day,
        malibu_observed=pins["malibu_palisades_rebuild_points_with_times"][
            "observed_at"
        ][:10],
    )
    cleaned["inputs"] = pins
    cleaned["counts"].update({sid: pin["rows"] for sid, pin in pins.items()})
    body = encode(cleaned)
    path = state / "cleaned" / str(day) / (digest(body) + ".json.gz")
    if not path.exists():
        write(path, gzip.compress(body, compresslevel=3, mtime=0))
    return path
