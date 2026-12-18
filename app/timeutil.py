"""Date helpers. Everything is rendered in the program timezone (IST)."""

from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


class MissingTimezone(ValueError):
    """A well-formed datetime that carries no UTC offset, so it could mean different instants."""


def parse_aware(value: str) -> datetime:
    """Parse an ISO-8601 datetime that carries an offset (or 'Z').

    Raises MissingTimezone if it is valid but has no offset, plain ValueError if it is not a datetime.
    """
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise MissingTimezone(value)
    try:
        return dt.astimezone(IST)
    except OverflowError:  # e.g. 9999-12-31T23:59Z: shifting to IST leaves the supported years
        raise ValueError("datetime is outside the supported range") from None


def iso(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat()


def parse_date(value: str) -> date:
    """Parse YYYY-MM-DD, or the day-first DD/MM/YYYY that some log rows use."""
    value = value.strip()
    if "/" in value:
        day, month, year = value.split("/")
        return date(int(year), int(month), int(day))
    return date.fromisoformat(value)
