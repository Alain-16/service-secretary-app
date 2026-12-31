"""Finds the times that we can offer to a customer. Our code does this, never an AI."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Rulebook, find_open_times, get_live_rules
from backend.operations.scheduling.booking_settings import (
    BookingSettings,
    get_booking_settings,
)
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import (
    BusyTime,
    CalendarPort,
    CalendarUnavailableError,
)
from backend.operations.scheduling.teams import list_teams
from backend.platform.errors import ConflictError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ArrivalWindow:
    """The team arrives between start and end. We plan the visit from the start."""

    start: datetime
    end: datetime
    visit_ends: datetime
    free_team_ids: tuple[UUID, ...] = ()


async def find_free_windows(
    session: AsyncSession,
    calendar: CalendarPort,
    service_id: str,
    first_day: date,
    last_day: date,
    now: datetime | None = None,
) -> list[ArrivalWindow]:
    """Return the windows in which at least one team is free.

    Raises a ConflictError if we can never book this, with the reason.
    """
    live = await get_live_rules(session)
    if live is None or live.rulebook.profile.timezone is None:
        raise ConflictError("The rulebook has no timezone, so nobody can book yet")
    if not is_offered(live.rulebook, service_id):
        raise ConflictError(f"The company does not offer {service_id}")
    settings = await get_booking_settings(session)
    if settings is None:
        raise ConflictError("The owner did not choose how long a visit takes")
    teams = await list_teams(session)
    if not teams:
        raise ConflictError("There is no team that can do a visit")

    now = now or datetime.now(UTC)
    windows = list_windows(
        live.rulebook, settings, service_id, first_day, last_day, now
    )
    if not windows:
        return []
    busy = await calendar.find_busy(
        [team.calendar_id for team in teams],
        windows[0].start,
        max(window.visit_ends for window in windows),
    )
    for team in teams:
        if team.calendar_id not in busy:
            # The ID of a calendar looks like an email address, and our log hides those.
            logger.warning("We cannot read the calendar of team %s", team.id)
    if not busy:
        raise CalendarUnavailableError  # we could not read one single calendar
    checked = (
        replace(window, free_team_ids=find_free_teams(window, teams, busy))
        for window in windows
    )
    return [window for window in checked if window.free_team_ids]


def is_offered(rules: Rulebook, service_id: str) -> bool:
    return any(
        service.id == service_id and service.offered for service in rules.services
    )


def list_windows(
    rules: Rulebook,
    settings: BookingSettings,
    service_id: str,
    first_day: date,
    last_day: date,
    now: datetime,
) -> list[ArrivalWindow]:
    """Divide the opening hours into windows, such as 8 to 10, 10 to 12, and so on."""
    timezone = rules.profile.timezone
    today = now.astimezone(timezone).date()
    first_day = max(first_day, today)
    last_day = min(last_day, today + timedelta(days=settings.days_ahead))
    earliest = now + timedelta(hours=settings.notice_hours)
    window_length = timedelta(minutes=settings.window_minutes)
    visit_length = timedelta(minutes=settings.find_minutes(service_id))

    found = {}
    for number in range((last_day - first_day).days + 1):
        day = first_day + timedelta(days=number)
        for opens, closes in find_open_times(rules, day):
            start = opens
            # The team must arrive, and normally also finish, before we close.
            while start + max(window_length, visit_length) <= closes:
                if start >= earliest:
                    # Two locations can have the same hours. Keep each window once.
                    found[start] = ArrivalWindow(
                        start=start.astimezone(timezone),
                        end=(start + window_length).astimezone(timezone),
                        visit_ends=(start + visit_length).astimezone(timezone),
                    )
                start += window_length
    return [found[start] for start in sorted(found)]


def find_free_teams(
    window: ArrivalWindow, teams: Sequence[Team], busy: dict[str, list[BusyTime]]
) -> tuple[UUID, ...]:
    """A team is free if nothing in its calendar touches the time of the visit."""
    return tuple(
        team.id
        for team in teams
        # Without an answer for this calendar we know nothing, so it is not free.
        if team.calendar_id in busy
        and not any(
            other.start < window.visit_ends and other.end > window.start
            for other in busy[team.calendar_id]
        )
    )
