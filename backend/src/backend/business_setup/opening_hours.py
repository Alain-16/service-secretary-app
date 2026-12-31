"""When is the company open?"""

from datetime import UTC, date, datetime, timedelta

from backend.business_setup.rulebook import MIDNIGHT, Location, Rulebook, WeekHours

DAYS = tuple(WeekHours.model_fields)  # monday first, like Python's weekday()


def is_open(rules: Rulebook, now: datetime | None = None) -> bool:
    """One open location is enough. If we do not know the hours, the answer is no."""
    if rules.profile.timezone is None:
        return False
    local = (now or datetime.now().astimezone()).astimezone(rules.profile.timezone)
    return any(is_location_open(location, local) for location in rules.locations)


def is_location_open(location: Location, local: datetime) -> bool:
    if local.date() in (location.closed_dates or []):
        return False
    periods = getattr(location.hours, DAYS[local.weekday()]) or []
    return any(
        period.opens <= local.time()
        and (local.time() < period.closes or period.closes == MIDNIGHT)
        for period in periods
    )


def find_open_times(rules: Rulebook, day: date) -> list[tuple[datetime, datetime]]:
    """Return each opening and closing time on this day, for all locations.

    The times are in UTC, the world clock. There, adding two hours is always right, also
    in the night when the clocks change.
    """
    timezone = rules.profile.timezone
    if timezone is None:
        return []
    found = set()
    for location in rules.locations:
        if day in (location.closed_dates or []):
            continue
        for period in getattr(location.hours, DAYS[day.weekday()]) or []:
            # Closing at 00:00 is the midnight at the end of this day.
            last_day = day + timedelta(days=period.closes == MIDNIGHT)
            opens = datetime.combine(day, period.opens, timezone)
            closes = datetime.combine(last_day, period.closes, timezone)
            found.add((opens.astimezone(UTC), closes.astimezone(UTC)))
    return sorted(found)
