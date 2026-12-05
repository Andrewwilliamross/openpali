"""Measure offline legacy receipt verification and type checks with bounded workers."""

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from time import perf_counter

from openpali.daily.ingest import SCHEMAS, validate
from openpali.daily.storage import rows_at


def check(folder):
    source = folder.parent.name
    try:
        rows = rows_at(folder)
        schema = json.loads((folder / "layer.json").read_bytes())
        validate(source, schema, rows, legacy=True)
        return source, len(rows), None
    except (ValueError, KeyError, OSError, TypeError) as exc:
        # Report the source and error class without copying field values to output.
        return source, 0, type(exc).__name__


def replay(archive, start, end, workers):
    receipts, identities, payloads = [], set(), set()
    selected_rows = 0
    for source in sorted(SCHEMAS):
        for path in sorted((archive / source).glob("*/manifest.json")):
            meta = json.loads(path.read_bytes())
            if meta.get("status") != "complete":
                continue
            finished = datetime.fromisoformat(meta["finished_at"]).astimezone(
                timezone.utc
            )
            if not start <= finished.date() <= end:
                continue
            identity = (source, finished)
            if identity in identities or meta["source_id"] != source:
                raise ValueError("duplicate or misfiled receipt")
            identities.add(identity)
            payloads.add((source, meta["rows_sha256"]))
            selected_rows += meta["rows"]
            receipts.append(path.parent)
    if not receipts:
        raise ValueError("no completed receipts in range")

    failures = Counter()
    ok_rows = ok_receipts = 0
    begin = perf_counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for source, rows, error in pool.map(check, receipts):
            if error:
                failures[f"{source}/{error}"] += 1
            else:
                ok_receipts += 1
                ok_rows += rows
    elapsed = perf_counter() - begin
    return {
        "start": str(start),
        "end": str(end),
        "workers": workers,
        "selected_receipts": len(receipts),
        "selected_rows": selected_rows,
        "distinct_source_payload_hashes": len(payloads),
        "valid_receipts": ok_receipts,
        "valid_rows": ok_rows,
        "failures": dict(sorted(failures.items())),
        "validation_seconds": round(elapsed, 3),
        "valid_rows_per_second": round(ok_rows / elapsed),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.workers < 1 or args.end < args.start:
        parser.error("provide positive workers and ordered dates")
    result = replay(args.archive, args.start, args.end, args.workers)
    print(json.dumps(result, indent=2))
    raise SystemExit(1 if result["failures"] else 0)
