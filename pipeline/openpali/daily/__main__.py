"""One process per daily run. Use a shared POSIX volume for durable state and writer locks."""

import argparse
import fcntl
import gzip
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

# An empty URL selects Prefect's temporary server but breaks its websocket client.
if os.environ.get("PREFECT_API_URL") == "":
    del os.environ["PREFECT_API_URL"]

import httpx
from prefect import flow, task

from .collect import Client, CollectionFailure, collect, sources
from .publish import publish, read_forecast
from .storage import digest, encode, now, write
from .vintage import archived, prepare
from openpali.trajectory.model import HALF_LIFE, Homes, forecast
from openpali.trajectory.timeline import build


@task(name="Collect indexed sources", persist_result=False)
def collection_task(run):
    with httpx.Client(
        timeout=45, headers={"User-Agent": "OpenPali/1.0 public recovery data"}
    ) as http:
        try:
            return collect(run, Client(http))
        except CollectionFailure as exc:
            return exc.entries


@task(name="Verify schemas and clean lot evidence", persist_result=False)
def cleaning_task(inputs, day, state, legacy):
    return prepare(inputs, day, state, legacy=legacy)


@task(name="Rebuild dated timelines", persist_result=False)
def timelines_task(cleaned, state):
    dest = state / "timelines" / cleaned.name
    if not dest.exists():
        write(dest, gzip.compress(encode(build(cleaned)), compresslevel=3, mtime=0))
    return dest


@task(name="Fit weekly stage transitions", persist_result=False)
def predict_task(timeline, cleaned, state):
    import sklearn
    from openpali.trajectory import model

    model_sha = digest(Path(model.__file__).read_bytes())
    config = {
        "model_sha256": model_sha,
        "sklearn": sklearn.__version__,
        "half_life_weeks": HALF_LIFE,
        "pace": os.environ.get("TRAJECTORY_PACE", "1") == "1",
    }
    data_hash = cleaned.name.split(".")[0]
    run_hash = digest(encode([config, data_hash, digest(timeline.read_bytes())]))
    dest = state / "predictions" / (run_hash + ".json.gz")
    if not dest.exists():
        data = json.loads(gzip.decompress(timeline.read_bytes()))
        pred = forecast(Homes(data))
        pred.update(
            model="weekly-stage-transition-v1",
            cleaned_sha256=data_hash,
            model_config=config,
        )
        write(dest, gzip.compress(encode(pred), compresslevel=5, mtime=0))
    return dest


@task(name="Score prior forecasts and publish", persist_result=False)
def publish_task(state, channel, pred, timeline, missing):
    data = json.loads(gzip.decompress(timeline.read_bytes()))
    data["missing_sources"] = missing
    return publish(state / "public", channel, read_forecast(pred), data)


@flow(name="OpenPali daily trajectories", persist_result=False)
def daily(day: date, state: Path, archive: Path, replay: bool = False):
    state.mkdir(parents=True, exist_ok=True)
    started = now()
    run_id = uuid4().hex
    with (state / "writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        step = "collection"
        record = {
            "started_at": started,
            "day": str(day),
            "mode": "replay" if replay else "live",
            "scheduler_job": os.environ.get("OPENPALI_SCHEDULER_JOB"),
            "run_id": run_id,
        }

        def progress(name):
            nonlocal step
            step = name
            write(
                state / ("replay-progress.json" if replay else "progress.json"),
                encode({**record, "step": step, "updated_at": now()}),
                replace=True,
            )

        try:
            progress("collection")
            indexed = {s["id"] for s in sources()}
            run = state / "raw" / str(day)
            legacy = False
            if replay:
                if run.exists():
                    inputs = {
                        sid: run / sid
                        for sid in indexed
                        if (run / sid / "manifest.json").is_file()
                    }
                else:
                    inputs = archived(archive, day)
                    legacy = True
            else:
                if day != datetime.now(timezone.utc).date():
                    raise ValueError("live collection date must be today UTC")
                results = collection_task(run)
                inputs = {
                    sid: run / sid
                    for sid, m in results.items()
                    if m["status"] == "complete"
                }
            missing = sorted(indexed - inputs.keys())
            record["missing_sources"] = missing
            if missing and not replay:
                write(
                    state / "alert.json",
                    encode(
                        {
                            **record,
                            "step": step,
                            "status": "incomplete",
                            "updated_at": now(),
                        }
                    ),
                    replace=True,
                )
                if set(missing) != {"ladbs_permit_detail_page"}:
                    raise RuntimeError("required sources failed: " + ", ".join(missing))
            progress("ingestion_and_cleaning")
            cleaned = cleaning_task(inputs, day, state, legacy)
            progress("timelines")
            timeline = timelines_task(cleaned, state)
            progress("prediction")
            pred = predict_task(timeline, cleaned, state)
            progress("scoring_and_publication")
            channel = "replay" if replay else "partial" if missing else "live"
            result = publish_task(state, channel, pred, timeline, missing)
            record["release"] = result
            if missing and not replay:
                step = "collection"
                raise RuntimeError(
                    "partial forecast published; missing " + ", ".join(missing)
                )
            record["status"] = "complete"
            if not replay:
                (state / "alert.json").unlink(missing_ok=True)
            return result
        except BaseException as exc:
            record.update(status="failed", failed_step=step, error=type(exc).__name__)
            if not replay:
                write(
                    state / "alert.json",
                    encode({**record, "updated_at": now()}),
                    replace=True,
                )
            raise
        finally:
            record["finished_at"] = now()
            write(state / "runs" / str(day) / (run_id + ".json"), encode(record))
            progress(record["status"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument(
        "--state",
        type=Path,
        default=Path(os.getenv("OPENPALI_DAILY_STATE", "data/out/daily")),
    )
    parser.add_argument("--archive", type=Path, default=Path("data/raw/snapshots"))
    parser.add_argument("--status", action="store_true")
    parser.add_argument(
        "--backtest", nargs="*", type=date.fromisoformat, metavar="YYYY-MM-DD"
    )
    args = parser.parse_args(argv)
    if args.backtest is not None:
        if args.replay or args.status:
            parser.error("--backtest cannot be combined with --replay or --status")
        days = args.backtest
        if not days:
            receipts = sorted(
                (args.archive / "lacounty_debris_parcels").glob("*/manifest.json")
            )
            if not receipts:
                parser.error("--backtest needs archive dates or a snapshot archive")
            last = date.fromisoformat(
                json.loads(receipts[-1].read_bytes())["finished_at"][:10]
            )
            days = [last - timedelta(weeks=2), last - timedelta(weeks=1), last]
        for day in sorted(set(days)):
            print(
                json.dumps(daily(day, args.state, args.archive, True), sort_keys=True)
            )
        return 0
    if args.status:
        from .status import health

        status = health(args.state)
        print(json.dumps(status, sort_keys=True))
        return 1 if status["stale"] or status["alert"] else 0
    result = daily(
        args.replay or datetime.now(timezone.utc).date(),
        args.state,
        args.archive,
        bool(args.replay),
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
