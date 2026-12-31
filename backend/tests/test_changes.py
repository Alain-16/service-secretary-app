"""A customer moves or cancels a visit. Only from the phone number of the booking."""

import asyncio
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from test_free_times import SETTINGS, VANCOUVER
from test_phone_line import NUMBER, twilio  # noqa: F401
from test_texts import Chat, chat  # noqa: F401
from test_visits import MemoryCalendar, calendar, next_monday  # noqa: F401

from backend.assistant.agents.receptionist.booking import (
    NOT_CLEAR,
    VisitBooker,
    VisitRequest,
    list_visits,
)
from backend.assistant.agents.receptionist.changing import (
    CANCELLED,
    MOVED,
    WAITS,
    CancelRequest,
    MoveRequest,
    VisitChanger,
    VisitsQuestion,
)
from backend.assistant.harness.definition import ToolContext
from backend.business_setup.contract import Action, AgentName
from backend.business_setup.permissions import grant
from backend.channels.models import CallSession, Conversation
from backend.control.contract import (
    ActionRequest,
    ActionStatus,
    AgentActor,
    submit_action,
)
from backend.control.models import ActionRecord, ExceptionCase
from backend.operations.scheduling.booking_settings import (
    BookingSettings,
    choose_booking_settings,
)
from backend.operations.scheduling.changes import cancel_visit
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import (
    CalendarEvent,
    CalendarRefusedError,
    CalendarUnavailableError,
)
from backend.platform.errors import ConflictError
from backend.platform.identity.models import User

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

OTHER = "+12505550199"
CHANGES = (Action.CANCEL_APPOINTMENT, Action.RESCHEDULE_APPOINTMENT)


class Customer:
    """One customer with a booked visit, on Monday from 10 to 12."""

    def __init__(self, context: ToolContext, calendar: MemoryCalendar) -> None:
        self.context = context
        self.calendar = calendar
        self.conversation_id = uuid4()

    async def start_conversation(self) -> None:
        async with self.context.session_factory() as session:
            session.add(Conversation(id=self.conversation_id))
            await session.commit()

    async def book(self, hour: int = 10, phone: str = "(250) 555-0177") -> None:
        request = VisitRequest(
            service_id="drain",
            start=next_monday(hour),
            customer_name="Sam Reed",
            phone=phone,
            address="12 Lake Road, Kelowna",
            zone_id=None,
            notes="The dog is friendly.",
            may_text=True,
        )
        await VisitBooker(self.conversation_id, None).book(self.context, request)

    def changer(self, number: str | None = NUMBER) -> VisitChanger:
        return VisitChanger(self.conversation_id, number)

    async def find(self, number: str | None = NUMBER) -> Any:
        return await self.changer(number).find(self.context, VisitsQuestion())

    async def visit_id(self) -> UUID:
        return UUID((await self.find())[0]["visit_id"])

    async def cancel(self, visit_id: UUID, number: str = NUMBER) -> str:
        request = CancelRequest(visit_id=visit_id)
        return await self.changer(number).cancel(self.context, request)

    async def move(self, visit_id: UUID, hour: int, number: str = NUMBER) -> str:
        request = MoveRequest(visit_id=visit_id, start=next_monday(hour))
        return await self.changer(number).move(self.context, request)

    def hours(self) -> list[int]:
        events = [event for day in self.calendar.events.values() for event in day]
        return sorted(event.start.astimezone(VANCOUVER).hour for event in events)

    async def rows(self, table: Any) -> list[Any]:
        async with self.context.session_factory() as session:
            return list(await session.scalars(select(table).order_by("created_at")))


@pytest.fixture
async def sam(session_factory, calendar: MemoryCalendar) -> Customer:
    async with session_factory() as session:
        user = await session.scalar(select(User))
        for action in CHANGES:
            await grant(session, user, action, AgentName.RECEPTIONIST)
    customer = Customer(ToolContext(AgentName.RECEPTIONIST, session_factory), calendar)
    await customer.start_conversation()
    await customer.book()
    return customer


async def change_settings(sam: Customer, **changes: Any) -> None:
    async with sam.context.session_factory() as session:
        user = await session.scalar(select(User))
        settings = BookingSettings(**(vars(SETTINGS) | changes))
        await choose_booking_settings(session, user, settings)


# --- Finding their visit ---------------------------------------------------------


async def test_find_their_visit(sam: Customer) -> None:
    await sam.book(14)
    await sam.book(12, phone=OTHER)
    first, second = await sam.find()
    monday = next_monday(10)
    assert first["when"] == (
        f"Monday {monday.day} {monday:%B %Y}, between 10:00 and 12:00"
    )
    assert (first["service_id"], first["can_change"]) == ("drain", True)
    assert "between 14:00" in second["when"]
    assert len(await sam.find(OTHER)) == 1
    assert await sam.find("+12505550000") == "There is no visit for this phone number."


async def test_a_hidden_number(sam: Customer) -> None:
    with pytest.raises(ConflictError, match="Take a message"):
        await sam.find(None)
    with pytest.raises(ConflictError, match="Take a message"):
        await sam.cancel(await sam.visit_id(), None)


async def test_the_team_changed_the_calendar_by_hand(sam: Customer) -> None:
    [event] = sam.calendar.events["one@x.com"]
    moved = CalendarEvent(
        **(vars(event) | {"start": next_monday(13), "end": next_monday(15)})
    )
    sam.calendar.events["one@x.com"] = [moved]
    [found] = await sam.find()
    assert "between 13:00 and 15:00" in found["when"]
    visit_id = UUID(found["visit_id"])
    sam.calendar.events["one@x.com"] = []
    assert "no visit" in await sam.find()
    with pytest.raises(ConflictError, match="not in the calendar any more"):
        await sam.cancel(visit_id)


async def test_too_late(sam: Customer) -> None:
    visit_id = await sam.visit_id()
    await change_settings(sam, notice_hours=24 * 15)
    [found] = await sam.find()
    assert found["can_change"] is False
    for change in (sam.cancel(visit_id), sam.move(visit_id, 14)):
        with pytest.raises(ConflictError, match="too late"):
            await change
    assert sam.hours() == [10]


# --- Cancelling --------------------------------------------------------------------


async def test_cancel(sam: Customer) -> None:
    visit_id = await sam.visit_id()
    assert await sam.cancel(visit_id) == CANCELLED
    assert sam.hours() == []
    assert "no visit" in await sam.find()
    # The customer wrote "yes" and then "thanks".
    assert await sam.cancel(visit_id) == CANCELLED
    async with sam.context.session_factory() as session:
        assert await list_visits(session, sam.conversation_id, VANCOUVER) == []
    # And they can book the same time again.
    await sam.book()
    assert sam.hours() == [10]


async def test_somebody_else_cannot_change_it(sam: Customer) -> None:
    visit_id = await sam.visit_id()
    for change in (sam.cancel(visit_id, OTHER), sam.move(visit_id, 14, OTHER)):
        with pytest.raises(ConflictError, match="no such visit for this phone number"):
            await change
    with pytest.raises(ConflictError, match="no such visit"):
        await sam.cancel(uuid4())  # an ID that the model made up
    assert sam.hours() == [10]


async def test_the_gateway_checks_the_number_itself(sam: Customer) -> None:
    """Also if our own tool would be wrong."""
    result = await submit_action(
        sam.context.session_factory,
        AgentActor(AgentName.RECEPTIONIST),
        ActionRequest(
            key="x",
            action=Action.CANCEL_APPOINTMENT,
            target_id=await sam.visit_id(),
            input={"conversation_id": str(uuid4()), "phone_number": "nobody"},
        ),
    )
    assert result.status is ActionStatus.REJECTED


async def test_two_at_the_same_moment(sam: Customer) -> None:
    visit_id = await sam.visit_id()
    answers = await asyncio.gather(
        sam.cancel(visit_id), sam.cancel(visit_id), return_exceptions=True
    )
    assert CANCELLED in answers
    assert sam.hours() == []


async def test_google_problems_while_cancelling(sam: Customer) -> None:
    visit_id = await sam.visit_id()
    sam.calendar.cannot_remove = CalendarRefusedError()
    with pytest.raises(ConflictError, match="Nothing was changed"):
        await sam.cancel(visit_id)
    sam.calendar.cannot_remove = CalendarUnavailableError()
    assert await sam.cancel(visit_id) == NOT_CLEAR
    sam.calendar.cannot_remove = None
    assert len(await sam.rows(ExceptionCase)) == 1


async def test_it_changed_while_we_waited_for_our_turn(sam: Customer) -> None:
    """The gateway checked it, and then the team deleted the visit by hand."""
    visit_id = await sam.visit_id()
    async with sam.context.session_factory() as session:
        team = await session.scalar(select(Team))
        sam.calendar.events["one@x.com"] = []
        with pytest.raises(ConflictError, match="not in the calendar any more"):
            await cancel_visit(session, sam.calendar, team.id, visit_id, uuid4())


# --- Moving --------------------------------------------------------------------------


async def test_move(sam: Customer) -> None:
    old_id = await sam.visit_id()
    assert await sam.move(old_id, 14) == MOVED
    [event] = sam.calendar.events["one@x.com"]
    assert sam.hours() == [14]
    assert event.title == "Drain cleaning: Sam Reed"
    assert "The dog is friendly." in event.description
    [found] = await sam.find()
    new_id = UUID(found["visit_id"])
    assert new_id != old_id and event.id == new_id.hex
    async with sam.context.session_factory() as session:
        [known] = await list_visits(session, sam.conversation_id, VANCOUVER)
    assert known.start.endswith("14:00")

    # The old one is history, and the new one can be moved again, and cancelled.
    with pytest.raises(ConflictError, match="already"):
        await sam.cancel(old_id)
    assert await sam.move(new_id, 8) == MOVED
    assert sam.hours() == [8]
    assert await sam.cancel(await sam.visit_id()) == CANCELLED
    assert sam.hours() == []


async def test_the_new_time_is_not_free(sam: Customer) -> None:
    await sam.book(14, phone=OTHER)
    with pytest.raises(ConflictError, match="Offer another time"):
        await sam.move(await sam.visit_id(), 14)
    assert sam.hours() == [10, 14]
    assert await sam.move(await sam.visit_id(), 12) == MOVED
    assert sam.hours() == [12, 14]


async def test_another_team_can_take_it(sam: Customer) -> None:
    await sam.book(14, phone=OTHER)
    async with sam.context.session_factory() as session:
        user = await session.scalar(select(User))
        session.add(Team(name="Two", calendar_id="two@x.com", added_by=user.id))
        await session.commit()
    sam.calendar.events["two@x.com"] = []
    assert await sam.move(await sam.visit_id(), 14) == MOVED
    assert [len(day) for day in sam.calendar.events.values()] == [1, 1]
    assert await sam.cancel(await sam.visit_id()) == CANCELLED
    assert sam.calendar.events["two@x.com"] == []


async def test_the_old_visit_cannot_be_removed(sam: Customer) -> None:
    """Then there are two visits, so a person must look at it."""
    sam.calendar.cannot_remove = CalendarRefusedError()
    assert await sam.move(await sam.visit_id(), 14) == NOT_CLEAR
    assert sam.hours() == [10, 14]
    assert len(await sam.rows(ExceptionCase)) == 1


# --- With the owner --------------------------------------------------------------------


async def test_without_the_permission(sam: Customer) -> None:
    visit_id = await sam.visit_id()
    async with sam.context.session_factory() as session:
        await session.execute(text("DELETE FROM action_permissions"))
        await session.commit()
    assert await sam.cancel(visit_id) == WAITS
    assert sam.hours() == [10]
    async with sam.context.session_factory() as session:
        waiting = await session.scalar(
            select(func.count(ActionRecord.id)).where(
                ActionRecord.status == ActionStatus.NEEDS_APPROVAL
            )
        )
    assert waiting == 1


# --- In a chat ------------------------------------------------------------------------


async def test_move_and_cancel_with_text_messages(chat: Chat, sam: Customer) -> None:
    await chat.work()
    assert "visit is booked" in chat.sms.sent.pop()[1]
    visit_id = str(await sam.visit_id())
    chat.says = [
        {"tool": "find_visits"},
        {
            "tool": "move_visit",
            "visit_id": visit_id,
            "start": next_monday(14).isoformat(),
        },
        "It is moved.",
    ]
    await chat.write("Yes, move it")
    assert sam.hours() == [14]
    # The receptionist just said it, so there is no second text.
    assert [body for _number, body in chat.sms.sent] == ["It is moved."]

    chat.says = [
        {"tool": "cancel_visit", "visit_id": str(await sam.visit_id())},
        "It is cancelled.",
    ]
    await chat.write("Sorry, please cancel it")
    assert sam.hours() == []
    assert len(chat.sms.sent) == 2


async def test_a_confirmation_after_a_call(chat: Chat, sam: Customer) -> None:
    await chat.work()
    assert "visit is booked" in chat.sms.sent[-1][1]
    in_a_call = Customer(sam.context, sam.calendar)
    await in_a_call.start_conversation()
    async with sam.context.session_factory() as session:
        session.add(
            CallSession(
                conversation_id=in_a_call.conversation_id,
                twilio_id="CA9",
                caller_number=NUMBER,
            )
        )
        await session.commit()
    await in_a_call.move(await sam.visit_id(), 14)
    await chat.work()
    number, body = chat.sms.sent[-1]
    assert number == NUMBER
    assert body.startswith("Your visit is moved.\nDrain cleaning\nMonday")
    assert "between 14:00 and 16:00" in body

    await in_a_call.cancel(await in_a_call.visit_id())
    await chat.work()
    monday: datetime = next_monday(14)
    assert chat.sms.sent[-1][1] == (
        f"Your visit on Monday {monday.day} {monday:%B} is cancelled.\n"
        "Was this not you? Reply to this text. Reply STOP to get no more texts."
    )
    assert len(chat.sms.sent) == 3
