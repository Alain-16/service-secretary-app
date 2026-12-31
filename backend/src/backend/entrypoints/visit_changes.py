"""Connects moving and cancelling a visit with the gateway."""

from datetime import datetime, timedelta
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Action, AgentName
from backend.control.booking import (
    Booking,
    CurrentVisit,
    find_booking,
    set_find_visit,
)
from backend.control.contract import ActionContext, ActionDefinition
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.operations.scheduling.booking_settings import get_booking_settings
from backend.operations.scheduling.changes import (
    can_still_change,
    cancel_visit,
    check_change,
    find_visit,
    move_visit,
)
from backend.operations.scheduling.ports import CalendarPort
from backend.operations.scheduling.visits import VisitDetails, check_visit
from backend.platform.errors import ConflictError
from backend.platform.phone_numbers import read_phone_number

# Waiting for our turn, and then at most seven questions to Google.
TIMEOUT_SECONDS = 90

NOT_THEIRS = "There is no such visit for this phone number. Nothing was changed"


class CancelDetails(BaseModel):
    """Our own code fills this in, and never the agent."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    phone_number: str  # the one that the customer calls or writes from


class MoveDetails(CancelDetails):
    start: AwareDatetime


async def find_their_booking(context: ActionContext) -> Booking:
    """Only somebody with the phone number of the booking may change it."""
    try:
        booking = await find_booking(context.session, context.target_id)
    except LookupError as error:
        raise ConflictError(NOT_THEIRS) from error
    number = read_phone_number(context.input.phone_number)
    if number is None or number != read_phone_number(booking.phone):
        raise ConflictError(NOT_THEIRS)
    if not booking.exists:
        raise ConflictError("This visit was moved or cancelled already")
    return booking


def with_new_start(booking: Booking, start: datetime) -> VisitDetails:
    return VisitDetails.model_validate(booking.details | {"start": start})


def register_visit_changes(calendar: CalendarPort) -> None:
    """From now on, this process can look up, move and cancel visits."""

    async def look_up(session: AsyncSession, booking: Booking) -> CurrentVisit | None:
        window = await find_visit(session, calendar, booking.team_id, booking.id)
        if window is None:
            return None
        return CurrentVisit(
            window.start, window.end, await can_still_change(session, window)
        )

    async def check_cancel(context: ActionContext) -> None:
        booking = await find_their_booking(context)
        await check_change(context.session, calendar, booking.team_id, booking.id)

    async def check_move(context: ActionContext) -> None:
        await check_cancel(context)
        booking = await find_their_booking(context)
        details = with_new_start(booking, context.input.start)
        await check_visit(context.session, calendar, details)

    async def run_cancel(context: ActionContext) -> str:
        booking = await find_their_booking(context)
        return await cancel_visit(
            context.session, calendar, booking.team_id, booking.id, context.action_id
        )

    async def run_move(context: ActionContext) -> str:
        booking = await find_their_booking(context)
        # The ID of this action is the ID of the new visit.
        return await move_visit(
            context.session,
            calendar,
            booking.team_id,
            booking.id,
            context.action_id,
            with_new_start(booking, context.input.start),
        )

    async def find_deadline(context: ActionContext) -> datetime:
        """If the owner must approve it, they must do that before the notice begins."""
        booking = await find_their_booking(context)
        settings = await get_booking_settings(context.session)
        start = min(booking.start, getattr(context.input, "start", booking.start))
        return start - timedelta(hours=settings.notice_hours)

    set_find_visit(look_up)
    for action, input_type, check, run in (
        (Action.CANCEL_APPOINTMENT, CancelDetails, check_cancel, run_cancel),
        (Action.RESCHEDULE_APPOINTMENT, MoveDetails, check_move, run_move),
    ):
        REGISTERED_ACTIONS[action] = ActionDefinition(
            input_type=input_type,
            agents=frozenset({AgentName.RECEPTIONIST}),
            roles=frozenset(),
            check=check,
            run=run,
            timeout_seconds=TIMEOUT_SECONDS,
            find_deadline=find_deadline,
        )
