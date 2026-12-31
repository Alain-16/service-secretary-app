"""What the agents need to know about visits: free times, and what was booked.

Looking something up changes nothing, so it does not go through the gateway.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Action
from backend.control.gateway.requests import ActionStatus
from backend.control.models import ActionRecord, ApprovalRequest
from backend.operations.scheduling.contract import ArrivalWindow
from backend.platform.errors import ConflictError
from backend.platform.phone_numbers import read_phone_number

# Nothing happened, for certain.
NOT_DONE = {
    ActionStatus.REJECTED,
    ActionStatus.FAILED,
    ActionStatus.DECLINED,
    ActionStatus.EXPIRED,
}

# The gateway is still working on it.
BUSY = {ActionStatus.RECEIVED, ActionStatus.RUNNING}

# Both put a visit in the calendar. Its ID is the ID of the action.
BOOKS = (Action.RESERVE_APPOINTMENT, Action.RESCHEDULE_APPOINTMENT)
# Both remove one. The target of the action is that visit.
REMOVES = (Action.CANCEL_APPOINTMENT, Action.RESCHEDULE_APPOINTMENT)

# Nobody can book further ahead than 60 days, so an older booking is over.
DAYS_TO_LOOK_BACK = 90


@dataclass(frozen=True)
class Booking:
    """What was booked. For a cancelled visit, it is what was booked before."""

    id: UUID
    conversation_id: UUID
    details: dict[str, Any]  # what the gateway received for the first booking
    start: datetime
    team_id: UUID | None  # None: it is not booked yet
    exists: bool  # False if it was moved, cancelled, or never booked
    was_approved: bool  # a person approved it, so the customer had to wait
    was_moved: bool = False
    was_cancelled: bool = False

    @property
    def service_id(self) -> str:
        return self.details["service_id"]

    @property
    def phone(self) -> str:
        return self.details["phone"]

    @property
    def address(self) -> str:
        return self.details["address"]

    @property
    def may_text(self) -> bool:
        return self.details.get("may_text", False)


@dataclass(frozen=True)
class CurrentVisit:
    """When the visit is now, from the calendar."""

    start: datetime
    end: datetime  # the end of the arrival window
    can_change: bool


FindTimes = Callable[
    [AsyncSession, str, date, date], Awaitable[Sequence[ArrivalWindow]]
]
FindVisit = Callable[[AsyncSession, Booking], Awaitable[CurrentVisit | None]]

_find_times: FindTimes | None = None
_find_visit: FindVisit | None = None


def set_find_times(function: FindTimes | None) -> None:
    """entrypoints/ gives us this function, because it needs the calendar."""
    global _find_times
    _find_times = function


def set_find_visit(function: FindVisit | None) -> None:
    global _find_visit
    _find_visit = function


async def find_times(
    session: AsyncSession, service_id: str, first_day: date, last_day: date
) -> Sequence[ArrivalWindow]:
    if _find_times is None:
        raise ConflictError("Booking is not set up. Take a message for the owner")
    return await _find_times(session, service_id, first_day, last_day)


async def find_visits_of(
    session: AsyncSession, phone_number: str
) -> list[tuple[Booking, CurrentVisit]]:
    """Return the coming visits of the customer with this phone number."""
    if _find_visit is None:
        raise ConflictError("Booking is not set up. Take a message for the owner")
    number = read_phone_number(phone_number)
    if number is None:
        return []
    found = []
    for visit_id in await list_booked_ids(session, number):
        booking = await find_booking(session, visit_id)
        if not booking.exists:
            continue
        # The team could have moved or deleted it in the calendar.
        visit = await _find_visit(session, booking)
        if visit is not None and visit.end > datetime.now(UTC):
            found.append((booking, visit))
    return sorted(found, key=lambda pair: pair[1].start)


async def list_booked_ids(session: AsyncSession, number: str) -> list[UUID]:
    oldest = datetime.now(UTC) - timedelta(days=DAYS_TO_LOOK_BACK)
    # Whoever moved a visit had the number of the booking, so that one is also right.
    phone = func.coalesce(
        ActionRecord.input["phone"].astext, ActionRecord.input["phone_number"].astext
    )
    rows = await session.execute(
        select(ActionRecord.id, phone).where(
            ActionRecord.action.in_(BOOKS),
            ActionRecord.status == ActionStatus.CONFIRMED,
            ActionRecord.created_at > oldest,
        )
    )
    # Customers write their number in many ways, so we compare them in Python.
    return [visit_id for visit_id, text in rows if read_phone_number(text) == number]


async def find_booking(session: AsyncSession, action_id: UUID) -> Booking:
    """action_id is what booked, moved or cancelled a visit. LookupError: none of them."""
    record = await session.get(ActionRecord, action_id)
    if record is None or record.action not in {*BOOKS, *REMOVES}:
        raise LookupError(action_id)
    was_approved = await session.get(ApprovalRequest, action_id) is not None
    team_id = UUID(record.result_ref) if record.result_ref else None
    is_booked = record.status is ActionStatus.CONFIRMED
    if record.action == Action.RESERVE_APPOINTMENT:
        return Booking(
            id=record.id,
            conversation_id=record.target_id,
            details=record.input,
            start=datetime.fromisoformat(record.input["start"]),
            team_id=team_id,
            exists=is_booked and not await was_removed(session, record.id),
            was_approved=was_approved,
        )
    # The details are in the booking that this action changed.
    earlier = await find_booking(session, record.target_id)
    is_move = record.action == Action.RESCHEDULE_APPOINTMENT
    return replace(
        earlier,
        id=record.id,
        conversation_id=UUID(record.input["conversation_id"]),
        start=datetime.fromisoformat(record.input["start"])
        if is_move
        else earlier.start,
        team_id=team_id,
        exists=is_move and is_booked and not await was_removed(session, record.id),
        was_approved=was_approved,
        was_moved=is_move,
        was_cancelled=not is_move,
    )


async def was_removed(session: AsyncSession, visit_id: UUID) -> bool:
    return any(
        change.status is ActionStatus.CONFIRMED
        for change in await list_changes(session, visit_id)
    )


@dataclass(frozen=True)
class ChangeRequest:
    """One time that an agent asked the gateway to move or cancel a visit."""

    action: Action
    status: ActionStatus

    @property
    def is_busy(self) -> bool:
        return self.status in BUSY


async def list_changes(session: AsyncSession, visit_id: UUID) -> list[ChangeRequest]:
    rows = await session.execute(
        select(ActionRecord.action, ActionRecord.status)
        .where(ActionRecord.target_id == visit_id, ActionRecord.action.in_(REMOVES))
        .order_by(ActionRecord.created_at)
    )
    return [ChangeRequest(Action(action), status) for action, status in rows]


@dataclass(frozen=True)
class BookingRequest:
    """One time that an agent asked the gateway for a visit at a certain time."""

    service_id: str
    start: datetime
    status: ActionStatus
    was_removed: bool  # moved or cancelled later

    @property
    def counts(self) -> bool:
        """It is booked, or it could still become a visit."""
        return self.status not in NOT_DONE and not self.was_removed

    @property
    def is_busy(self) -> bool:
        return self.status in BUSY


async def list_booking_requests(
    session: AsyncSession, conversation_id: UUID
) -> list[BookingRequest]:
    """Return every request from this conversation, the oldest first."""
    records = await session.scalars(
        select(ActionRecord)
        .where(
            ActionRecord.action.in_(BOOKS),
            or_(
                ActionRecord.target_id == conversation_id,
                ActionRecord.input["conversation_id"].astext == str(conversation_id),
            ),
        )
        .order_by(ActionRecord.created_at)
    )
    found = []
    for record in records:
        booking = await find_booking(session, record.id)
        found.append(
            BookingRequest(
                service_id=booking.service_id,
                start=booking.start,
                status=record.status,
                was_removed=await was_removed(session, record.id),
            )
        )
    return found
