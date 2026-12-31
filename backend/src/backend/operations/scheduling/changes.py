"""Moves or cancels a visit that is in a calendar.

The calendar decides what is true. The team can move or delete a visit there by hand.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import get_live_rules
from backend.operations.scheduling.booking_settings import get_booking_settings
from backend.operations.scheduling.events import AppointmentCancelled
from backend.operations.scheduling.free_times import ArrivalWindow
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import (
    CalendarPort,
    CalendarRefusedError,
    CalendarUnavailableError,
)
from backend.operations.scheduling.visits import (
    VisitDetails,
    book_visit,
    wait_for_our_turn,
)
from backend.platform.errors import ConflictError
from backend.platform.events.publishing import publish_event


async def find_visit(
    session: AsyncSession, calendar: CalendarPort, team_id: UUID, visit_id: UUID
) -> ArrivalWindow | None:
    """Return when the visit is now. None: it is not in the calendar of this team."""
    team = await session.get(Team, team_id)
    live = await get_live_rules(session)
    settings = await get_booking_settings(session)
    if team is None or live is None or settings is None:
        return None
    try:
        times = await calendar.find_event(team.calendar_id, visit_id.hex)
    except CalendarUnavailableError as error:
        # We only asked, so we know for certain that nothing was changed.
        raise ConflictError(
            "The calendar does not answer now. Nothing was changed"
        ) from error
    if times is None:
        return None
    timezone = live.rulebook.profile.timezone
    return ArrivalWindow(
        start=times.start.astimezone(timezone),
        end=(times.start + timedelta(minutes=settings.window_minutes)).astimezone(
            timezone
        ),
        visit_ends=times.end.astimezone(timezone),
        free_team_ids=(),
    )


async def can_still_change(session: AsyncSession, window: ArrivalWindow) -> bool:
    """The notice for booking also counts here: after that, the team has planned its day."""
    settings = await get_booking_settings(session)
    notice = timedelta(hours=settings.notice_hours)
    return window.start - notice > datetime.now(UTC)


async def check_change(
    session: AsyncSession, calendar: CalendarPort, team_id: UUID, visit_id: UUID
) -> ArrivalWindow:
    """Return when the visit is now, or raise a ConflictError if it cannot be changed."""
    window = await find_visit(session, calendar, team_id, visit_id)
    if window is None:
        raise ConflictError(
            "This visit is not in the calendar any more. Nothing was changed"
        )
    if not await can_still_change(session, window):
        raise ConflictError(
            "It is too late to change this visit. Nothing was changed. Only a person can"
            " decide this"
        )
    return window


async def move_visit(
    session: AsyncSession,
    calendar: CalendarPort,
    old_team_id: UUID,
    old_visit_id: UUID,
    new_visit_id: UUID,
    details: VisitDetails,
) -> str:
    """Book the new time, and then remove the old one. Return the ID of the new team.

    In this order, the customer never ends up without a visit. If the old one cannot be
    removed, that is not a ConflictError, so a person gets it.
    """
    await wait_for_our_turn(session)
    await check_change(session, calendar, old_team_id, old_visit_id)
    new_team_id = await book_visit(session, calendar, new_visit_id, details)
    old_team = await session.get_one(Team, old_team_id)
    await calendar.remove_event(old_team.calendar_id, old_visit_id.hex)
    return new_team_id


async def cancel_visit(
    session: AsyncSession,
    calendar: CalendarPort,
    team_id: UUID,
    visit_id: UUID,
    cancellation_id: UUID,
) -> str:
    """Remove the visit from the calendar. A ConflictError means: it is still there."""
    await wait_for_our_turn(session)
    await check_change(session, calendar, team_id, visit_id)
    team = await session.get_one(Team, team_id)
    try:
        await calendar.remove_event(team.calendar_id, visit_id.hex)
    except CalendarRefusedError as error:
        raise ConflictError("The calendar refused it. Nothing was changed") from error
    publish_event(
        session,
        AppointmentCancelled(),
        source="scheduling",
        subject_id=cancellation_id,
        source_version=1,
    )
    return str(team_id)
