from datetime import date

from palisades.dates import from_epoch_ms, from_iso as from_iso, from_oracle as from_usace

FIRE = date(2025, 1, 7)


def from_ms(value):
    day = from_epoch_ms(value)
    return day if day and day >= FIRE else None


def observed(value, parser, cutoff):
    day = parser(value)
    return day.isoformat() if day and FIRE <= day <= cutoff else None
