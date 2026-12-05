"""Offline capacity, change and cohort probe. Prints only aggregate statistics."""

import argparse
import gzip
import hashlib
import json
import statistics
import tempfile
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from time import perf_counter

import pyarrow as pa
import pyarrow.parquet as pq

from openpali.daily.storage import rows_at
from openpali.domain.policy import PermitQualification, classify_permit
from openpali.trajectory.dates import from_ms, observed
from openpali.trajectory.matching import Lots
from openpali.trajectory.permits import is_primary

PERMITS = "ladbs_wf_permits_tbl"
PARCELS = "lacounty_debris_parcels"
# Inputs to matching, milestone dates and permit classification in daily.clean.
# A change outside this projection could matter to another consumer.
PROJECTED = (
    "APN",
    "ADDRESS",
    "SUBMIT_DATE",
    "PC_APPROVED_DATE",
    "ISSUE_DATE",
    "COFO_DATE",
    "CORRECTIONS_ISSUED_DATE",
    "PERMIT_TYPE",
    "PALISADES_WF_REBUILD",
    "ZONE_USE_DESC",
    "WORK_DESC",
    "OFFICE",
    "ELIGIBILITY_DETAIL",
)
GROUPS = ["PERMIT_TYPE", "PALISADES_WF_REBUILD", "ZONE_USE_DESC"]


def inventory(folder):
    indexed = {}
    for row in rows_at(folder):
        key = row["PERMIT"]
        if not key or key in indexed:
            raise ValueError("permit comparison needs a complete unique business key")
        indexed[key] = row
    return indexed


def changes(before, after):
    common = before.keys() & after.keys()
    changed = [k for k in common if before[k] != after[k]]

    # Apply group contributions as signed deltas and reconcile against a full scan.
    def group(row):
        return tuple(row[field] for field in GROUPS)

    counts = Counter(map(group, before.values()))
    moved = [k for k in changed if group(before[k]) != group(after[k])]
    counts.subtract(group(before[k]) for k in before.keys() - after.keys())
    counts.subtract(group(before[k]) for k in moved)
    counts.update(group(after[k]) for k in after.keys() - before.keys())
    counts.update(group(after[k]) for k in moved)
    if counts != Counter(map(group, after.values())):
        raise ValueError("incremental policy grouping differs from full recomputation")
    return {
        "changed_group": len(moved),
        "previous": len(before),
        "current": len(after),
        "appeared": len(after.keys() - before.keys()),
        "absent": len(before.keys() - after.keys()),
        "changed_any_field": len(changed),
        "changed_projected_fields": sum(
            any(before[k][field] != after[k][field] for field in PROJECTED)
            for k in changed
        ),
        "identical": len(common) - len(changed),
    }


def cohorts(parcels, permits, cutoff):
    lots = Lots(
        row
        for row in parcels
        if row["USETYPE"] == "Residential"
        and str(row["DAMAGE"]).startswith("Destroyed")
    )
    civic, trajectory = set(), set()
    counts = {"matched": 0, "civic_applications": 0, "trajectory_applications": 0}
    for row in permits.values():
        lot = lots.match(row["APN"], row["ADDRESS"])
        if lot is None:
            continue
        counts["matched"] += 1
        if not observed(row["SUBMIT_DATE"], from_ms, cutoff):
            continue
        classified = classify_permit(row["PERMIT_TYPE"], row["PALISADES_WF_REBUILD"])
        if (
            classified.qualification
            == PermitQualification.QUALIFYING_REBUILD_APPLICATION
        ):
            counts["civic_applications"] += 1
            civic.add(lot)
        if is_primary(row):
            counts["trajectory_applications"] += 1
            trajectory.add(lot)
    return {
        **counts,
        "destroyed_lots": len(lots.parcels),
        "civic_lots": len(civic),
        "trajectory_lots": len(trajectory),
        "only_civic_lots": len(civic - trajectory),
        "only_trajectory_lots": len(trajectory - civic),
    }


def group_counts(table):
    result = table.group_by(GROUPS, use_threads=False).aggregate([("PERMIT", "count")])
    return {
        tuple(row[name] for name in GROUPS): row["PERMIT_count"]
        for row in result.to_pylist()
    }


def scan(folder, indexed, passes):
    def scan_json():
        with gzip.open(folder / "rows.json.gz") as stream:
            rows = json.load(stream)
        return Counter(tuple(row[name] for name in GROUPS) for row in rows)

    def median_ms(read, reference):
        samples = []
        for _ in range(passes):
            start = perf_counter()
            counts = read()
            samples.append((perf_counter() - start) * 1000)
            if counts != reference:
                raise ValueError("group counts differ between formats")
        return round(statistics.median(samples), 3)

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "permits.parquet"
        start = perf_counter()
        table = pa.Table.from_pylist(list(indexed.values()))
        pq.write_table(table, path, compression="zstd")
        conversion_ms = (perf_counter() - start) * 1000

        def scan_parquet():
            return group_counts(
                pq.read_table(path, columns=GROUPS + ["PERMIT"], use_threads=False)
            )

        expected = group_counts(table)
        # One warm-up on both formats. Keep verification outside the measured interval.
        if scan_json() != expected or scan_parquet() != expected:
            raise ValueError("warm-up group count mismatch")
        if sum(expected.values()) != len(indexed):
            raise ValueError("missing permits in grouping")
        return {
            "groups": len(expected),
            "rows": len(indexed),
            "warm_passes": passes,
            "gzip_json_bytes": (folder / "rows.json.gz").stat().st_size,
            "parquet_bytes": path.stat().st_size,
            "arrow": pa.__version__,
            "conversion_from_parsed_rows_ms": round(conversion_ms, 3),
            "json_median_ms": median_ms(scan_json, expected),
            "parquet_median_ms": median_ms(scan_parquet, expected),
        }


def profile(daily, prior, passes):
    cutoff = date.fromisoformat(daily.name)
    total_rows = compressed = uncompressed = 0
    manifests = sorted(daily.glob("*/manifest.json"))
    for manifest in manifests:
        meta = json.loads(manifest.read_bytes())
        payload = (manifest.parent / "rows.json.gz").read_bytes()
        decoded = gzip.decompress(payload)
        finished = datetime.fromisoformat(meta["finished_at"]).astimezone(timezone.utc)
        if (
            meta["status"] != "complete"
            or finished.date() != cutoff
            or meta["source_id"] != manifest.parent.name
            or hashlib.sha256(decoded).hexdigest() != meta["rows_sha256"]
            or len(json.loads(decoded)) != meta["rows"]
        ):
            raise ValueError(f"invalid source receipt at {manifest}")
        total_rows += meta["rows"]
        compressed += len(payload)
        uncompressed += len(decoded)
    previous = json.loads((prior / "manifest.json").read_bytes())
    current = json.loads((daily / PERMITS / "manifest.json").read_bytes())
    if previous["source_id"] != PERMITS or datetime.fromisoformat(
        previous["finished_at"]
    ) >= datetime.fromisoformat(current["finished_at"]):
        raise ValueError("expected an earlier receipt for the same permit source")
    before, after = inventory(prior), inventory(daily / PERMITS)
    return {
        "day": str(cutoff),
        "completed_sources": len(manifests),
        "rows": total_rows,
        "gzip_json_bytes": compressed,
        "json_bytes": uncompressed,
        "permit_receipts": [previous["rows_sha256"], current["rows_sha256"]],
        "permit_changes": changes(before, after),
        "matched_and_dated_cohorts": cohorts(rows_at(daily / PARCELS), after, cutoff),
        "policy_group_scan": scan(daily / PERMITS, after, passes),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--daily",
        type=Path,
        required=True,
        help="daily/raw/YYYY-MM-DD directory with completed receipts",
    )
    parser.add_argument(
        "--prior-permits",
        type=Path,
        required=True,
        help="earlier ladbs_wf_permits_tbl receipt directory",
    )
    parser.add_argument("--passes", type=int, default=5)
    args = parser.parse_args()
    if args.passes < 1:
        parser.error("--passes must be positive")
    print(json.dumps(profile(args.daily, args.prior_permits, args.passes), indent=2))
