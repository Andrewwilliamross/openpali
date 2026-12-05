from datetime import date, datetime, timezone

FIRE = date(2025, 1, 7)


def from_ms(value) -> date | None:
    try:
        day = datetime.fromtimestamp(int(value) / 1000, timezone.utc).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return day if day >= FIRE else None


def from_iso(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def from_usace(value) -> date | None:
    try:
        return datetime.strptime(str(value)[:9], "%d-%b-%y").date()
    except ValueError:
        return None


def from_usace_or_slash(value) -> date | None:
    try:
        return datetime.strptime(str(value), "%m/%d/%Y").date()
    except ValueError:
        return None


def observed(value, parser, cutoff):
    day = parser(value)
    return day.isoformat() if day and FIRE <= day <= cutoff else None
