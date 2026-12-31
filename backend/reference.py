# Step 5 (booking), unit 3: book a visit. Tested code to compare with, in this order.
# NEW: the whole file. EDIT: only the parts shown; the rest of the file stays the same.
# No new package, and no migration.


# ==============================================================================
# STEP 1 · EDIT · src/backend/operations/scheduling/ports.py
# Two new classes above BusyTime, and add_event at the end of CalendarPort.
# ==============================================================================

class CalendarRefusedError(Exception):
    """The calendar clearly said no, so nothing was changed."""


@dataclass(frozen=True)
class CalendarEvent:
    # Lowercase letters a to v and digits. With our own ID we can find it again.
    id: str
    title: str
    start: datetime
    end: datetime
    address: str
    description: str


# CalendarPort, complete:
class CalendarPort(Protocol):
    """Every calendar product that we connect must be able to do this."""

    # The owner shares a calendar with this email address.
    address: str

    async def find_access(self, calendar_id: str) -> CalendarAccess: ...

    async def find_busy(
        self, calendar_ids: Sequence[str], start: datetime, end: datetime
    ) -> dict[str, list[BusyTime]]:
        """A calendar that we cannot read is missing in the answer. It is not free."""
        ...

    async def add_event(self, calendar_id: str, event: CalendarEvent) -> None:
        """Return only if the event is in the calendar for certain.

        CalendarRefusedError: it is not there. CalendarUnavailableError: we do not know.
        """
        ...


# ==============================================================================
# STEP 2 · EDIT · src/backend/integrations/google_calendar/calendar.py
# Add CalendarEvent and CalendarRefusedError to the import from ports.
# Then two new functions in the class GoogleCalendar, between find_busy and send.
# ==============================================================================

class GoogleCalendar:  # ... only the two new functions ...

    async def add_event(self, calendar_id: str, event: CalendarEvent) -> None:
        url = write_events_url(calendar_id)
        details = {
            "id": event.id,
            "summary": event.title,
            "location": event.address,
            "description": event.description,
            "start": {"dateTime": event.start.isoformat()},
            "end": {"dateTime": event.end.isoformat()},
        }
        try:
            response = await self.send("POST", url, json=details)
        except CalendarUnavailableError:
            response = None  # perhaps Google saved it, and only the answer got lost
        if response is not None:
            # CONFLICT means that an event with this ID exists. Only we use this ID.
            if response.is_success or response.status_code == httpx2.codes.CONFLICT:
                return
            if response.is_client_error:
                logger.warning("Google refused a visit: %s", response.text)
                raise CalendarRefusedError
        if not await self.has_event(url, event.id):
            raise CalendarUnavailableError

    async def has_event(self, events_url: str, event_id: str) -> bool:
        response = await self.send("GET", f"{events_url}/{event_id}")
        if response.status_code == httpx2.codes.NOT_FOUND:
            return False
        # Google still shows a deleted event for some time, as "cancelled".
        return read_answer(response).get("status") != "cancelled"


# ==============================================================================
# STEP 3 · NEW · src/backend/operations/scheduling/visits.py
# THE HEART of this unit: books a visit, and never twice.
# ==============================================================================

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
from backend.operations.scheduling.free_times import ArrivalWindow, find_free_windows
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import (
    CalendarEvent,
    CalendarPort,
    CalendarRefusedError,
    CalendarUnavailableError,
)
from backend.platform.errors import ConflictError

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


# ==============================================================================
# STEP 4 · NEW · src/backend/entrypoints/booking_action.py
# Tells the gateway how to book. It is in entrypoints/, because operations may not
# import control, and only entrypoints/ may connect the two.
# ==============================================================================

"""Connects booking with the gateway. The API and the voice process both use this."""

from datetime import datetime

from backend.business_setup.contract import Action, AgentName
from backend.control.contract import ActionContext, ActionDefinition
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.operations.scheduling.ports import CalendarPort
from backend.operations.scheduling.visits import (
    VisitDetails,
    book_visit,
    check_visit,
    find_booking_deadline,
)

# Waiting for our turn, and then three questions to Google, of at most 10 seconds each.
TIMEOUT_SECONDS = 50


def register_booking(calendar: CalendarPort) -> None:
    """From now on, this process can book visits."""

    async def check(context: ActionContext) -> None:
        await check_visit(context.session, calendar, context.input)

    async def run(context: ActionContext) -> str:
        # The ID of the action is also the ID of the visit. So one action can never
        # become two visits.
        return await book_visit(
            context.session, calendar, context.action_id, context.input
        )

    async def find_deadline(context: ActionContext) -> datetime:
        return await find_booking_deadline(context.session, context.input)

    REGISTERED_ACTIONS[Action.RESERVE_APPOINTMENT] = ActionDefinition(
        input_type=VisitDetails,
        agents=frozenset({AgentName.RECEPTIONIST}),
        roles=frozenset(),
        check=check,
        run=run,
        timeout_seconds=TIMEOUT_SECONDS,
        find_deadline=find_deadline,
    )


# ==============================================================================
# STEP 5 · EDIT · src/backend/entrypoints/api.py
# One import, above the one of RequestLog, and two lines in lifespan, directly below
# app.state.calendar = calendar.
# ==============================================================================

from backend.entrypoints.booking_action import register_booking

if calendar is not None:
    register_booking(calendar)


# ==============================================================================
# STEP 6 · EDIT · src/backend/entrypoints/voice.py
# Two imports, and lifespan. New in it: the five lines with key_file and calendar, and
# the two lines below yield.
# ==============================================================================

from backend.entrypoints.booking_action import register_booking
from backend.integrations.google_calendar.calendar import create_google_calendar


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = Settings()
    needed = (
        settings.voice_url,
        settings.twilio_account_sid,
        settings.twilio_auth_token,
    )
    if None in needed:
        raise RuntimeError(
            "Set VOICE_URL, TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env first"
        )
    app.state.settings = settings
    app.state.voice_model = create_voice_model(settings)
    app.state.expected_calls = ExpectedCalls()
    app.state.twilio = create_twilio_client(settings)
    transferrer = CallTransferrer(app.state.twilio, settings.voice_url.rstrip("/"))
    REGISTERED_ACTIONS[Action.TRANSFER_CALL] = transferrer.create_action()
    key_file = settings.google_calendar_key
    calendar = create_google_calendar(key_file) if key_file else None
    if calendar is not None:
        register_booking(calendar)
    engine = create_database_engine(settings.database_url.get_secret_value())
    app.state.session_factory = create_session_factory(engine)
    async with app.state.session_factory() as session:
        await end_lost_calls(session)

    yield

    if calendar is not None:
        await calendar.close()
    await engine.dispose()


# ==============================================================================
# STEP 7 · EDIT · src/backend/assistant/harness/runners/voice.py
# Not about booking: this repairs a small mistake from the phone calls. If the caller
# hung up while a line was being saved, that line was saved twice. Three places in the
# class LiveCall.
# ==============================================================================

# 1. In __init__, below self.lines_done = 0:
#     self.saving = asyncio.Lock()
#
# 2. In run, this replaces the line following.cancel():
#     # Never stop in the middle of saving a line, or we would save it twice.
#     async with self.saving:
#         following.cancel()
#
# 3. In follow, this replaces the line await self.save_lines():
#     async with self.saving:
#         await self.save_lines()
