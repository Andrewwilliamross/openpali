import json
from datetime import date, datetime, timedelta, timezone


def health(state, at=None):
    at = at or datetime.now(timezone.utc)
    path = state / "public/live/current.json"
    stamp = json.loads(path.read_bytes())["as_of"] if path.is_file() else None
    alert = state / "alert.json"
    failure = json.loads(alert.read_bytes()) if alert.is_file() else None
    stale = not stamp or at.date() - date.fromisoformat(stamp) > timedelta(days=1)
    receipts = []
    for path in sorted((state / "runs").glob("*/*.json")):
        record = json.loads(path.read_bytes())
        if (
            record["mode"] == "live"
            and record["status"] == "complete"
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
        "consecutive_scheduled_days": streak,
        "last_scheduled_success": str(latest) if latest else None,
    }
