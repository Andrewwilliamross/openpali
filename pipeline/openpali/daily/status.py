import json
from datetime import date, datetime, timedelta, timezone


def health(state, at=None):
    at = at or datetime.now(timezone.utc)
    path = state / "public/live/current.json"
    stamp = json.loads(path.read_bytes())["as_of"] if path.is_file() else None
    alert = state / "alert.json"
    failure = json.loads(alert.read_bytes()) if alert.is_file() else None
    stale = not stamp or at.date() - date.fromisoformat(stamp) > timedelta(days=1)
    progress_path = state / "progress.json"
    progress = json.loads(progress_path.read_bytes()) if progress_path.is_file() else {}
    step = progress.get("step")
    if step and step not in {"complete", "failed"}:
        elapsed = at - datetime.fromisoformat(progress["updated_at"])
        limit = timedelta(hours=20 if step == "collection" else 2)
        if elapsed > limit:
            stale = True
            failure = failure or {
                "step": step,
                "status": "stalled",
                "since": progress["updated_at"],
            }
    receipts = []
    for path in sorted((state / "runs").glob("*/*.json")):
        record = json.loads(path.read_bytes())
        if (
            record["mode"] == "live"
            and record.get("status") == "complete"
            and record.get("scheduler_job")
        ):
            day = date.fromisoformat(record["day"])
            finished = datetime.fromisoformat(record["finished_at"]).astimezone(
                timezone.utc
            )
            if finished.date() == day and finished <= at:
                receipts.append(day)
    days = set(receipts)
    latest = max(days) if days else None
    last = latest
    while last in days:
        last -= timedelta(days=1)
    streak = (latest - last).days if latest else 0
    return {
        "as_of": stamp,
        "stale": stale,
        "alert": failure,
        "step": step,
        "consecutive_scheduled_days": streak,
        "last_scheduled_success": str(latest) if latest else None,
    }
