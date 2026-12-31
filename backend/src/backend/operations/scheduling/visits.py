"""Books a visit: checks that the time is still free, and writes it in the calendar."""

from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Rulebook, get_live_rules
from backend.operations.scheduling.booking_settings import get_booking_settings
from backend.operations.scheduling.events import AppointmentConfirmed
from backend.operations.scheduling.free_times import ArrivalWindow, find_free_windows
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import (
    CalendarEvent,
    CalendarPort,
    CalendarRefusedError,
    CalendarUnavailableError,
)
from backend.platform.errors import ConflictError
from backend.platform.events.publishing import publish_event

# Any number is fine, as long as every booking uses the same one.
BOOKING_LOCK = 20_270_101

ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


class VisitDetails(BaseModel):
    """What we must know to book a visit."""

    model_config = ConfigDict(extra="forbid")

    service_id: ShortText
    # The start of an arrival window that we offered.
    start: AwareDatetime
    customer_name: ShortText
    phone: ShortText
    address: ShortText
    # In which area of the rulebook the address is.
    zone_id: ShortText | None = None
    notes: Annotated[str, StringConstraints(max_length=1000)] = ""
    # Did the customer agree to get the confirmation as a text message?
    may_text: bool = False


async def check_visit(
    session: AsyncSession, calendar: CalendarPort, details: VisitDetails
) -> ArrivalWindow:
    """Return the window, or raise a ConflictError with the reason why it is not possible.

    This changes nothing.
    """
    live = await get_live_rules(session)
    if live is None or live.rulebook.profile.timezone is None:
        raise ConflictError("The rulebook has no timezone, so nobody can book yet")
    check_area(live.rulebook, details)
    day = details.start.astimezone(live.rulebook.profile.timezone).date()
    try:
        windows = await find_free_windows(
            session, calendar, details.service_id, day, day
        )
    except CalendarUnavailableError as error:
        # We only asked, so we know for certain that nothing was booked.
        raise ConflictError(
            "The calendar does not answer now. Nothing was booked"
        ) from error
    for window in windows:
        if window.start == details.start:
            return window
    raise ConflictError("This time is not free. Nothing was booked. Offer another time")


def check_area(rules: Rulebook, details: VisitDetails) -> None:
    """If the company only works in some areas, the address must be in one of them."""
    allowed = {zone.id for zone in rules.zones}
    for service in rules.services:
        if service.id == details.service_id and service.zone_ids is not None:
            allowed = set(service.zone_ids)
    if allowed and details.zone_id not in allowed:
        raise ConflictError(
            "The company does not do this in that area. Nothing was booked"
        )


async def book_visit(
    session: AsyncSession, calendar: CalendarPort, visit_id: UUID, details: VisitDetails
) -> str:
    """Write the visit in the calendar of a free team, and return the ID of the team.

    A ConflictError means that nothing was booked. After any other error, we do not know.
    """
    await wait_for_our_turn(session)
    # Look again: since we offered this time, somebody else could have taken it.
    window = await check_visit(session, calendar, details)
    team = await session.get_one(Team, window.free_team_ids[0])
    event = write_event(visit_id, window, details, await find_name(session, details))
    try:
        await calendar.add_event(team.calendar_id, event)
    except CalendarRefusedError as error:
        raise ConflictError("The calendar refused it. Nothing was booked") from error
    # The gateway saves this together with the result.
    publish_event(
        session,
        AppointmentConfirmed(arrives_before=window.end),
        source="scheduling",
        subject_id=visit_id,
        source_version=1,
    )
    return str(team.id)


async def wait_for_our_turn(session: AsyncSession) -> None:
    """Only one booking at a time, also between the API and the voice process.

    Google lets two events overlap. PostgreSQL gives this lock to one booking, and the
    others wait. It is free again when the gateway saves the result, or after an error.
    """
    await session.execute(text("SET LOCAL lock_timeout = '10s'"))
    try:
        await session.execute(select(func.pg_advisory_xact_lock(BOOKING_LOCK)))
    except OperationalError as error:
        raise ConflictError(
            "Too many bookings at this moment. Nothing was booked. Try it again"
        ) from error


async def find_name(session: AsyncSession, details: VisitDetails) -> str:
    live = await get_live_rules(session)
    names = {service.id: service.name for service in live.rulebook.services}
    return names[details.service_id]


def write_event(
    visit_id: UUID, window: ArrivalWindow, details: VisitDetails, service_name: str
) -> CalendarEvent:
    """What the team sees in its calendar."""
    lines = [
        f"The customer expects you between {window.start:%H:%M} and {window.end:%H:%M}.",
        f"Customer: {details.customer_name}",
        f"Phone: {details.phone}",
    ]
    if details.notes:
        lines.append(f"Notes: {details.notes}")
    lines.append("Booked by the AI receptionist.")
    return CalendarEvent(
        id=visit_id.hex,
        title=f"{service_name}: {details.customer_name}",
        start=window.start,
        end=window.visit_ends,
        address=details.address,
        description="\n".join(lines),
    )


async def find_booking_deadline(
    session: AsyncSession, details: VisitDetails
) -> datetime:
    """If the owner must approve it, they must do that before it is too late to book."""
    settings = await get_booking_settings(session)
    hours = settings.notice_hours if settings else 0
    return details.start - timedelta(hours=hours)
