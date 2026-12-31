"""The receptionist books a visit: in a chat, and with her tools alone."""

import asyncio
import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import Login, new_browser
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select, text
from test_visits import MemoryCalendar, calendar, next_monday  # noqa: F401

from backend.assistant.agents.receptionist.booking import (
    ANSWERS,
    NOT_CLEAR,
    TimesQuestion,
    VisitBooker,
    VisitRequest,
    list_visits,
    look_up_times,
)
from backend.assistant.evals.examples import Example, Expects
from backend.assistant.evals.replay import play
from backend.assistant.harness.definition import ToolContext
from backend.business_setup.contract import AgentName
from backend.channels.models import OwnerMessage
from backend.control.contract import ActionStatus
from backend.control.models import ActionRecord
from backend.entrypoints.api import app
from backend.operations.scheduling.ports import CalendarUnavailableError
from backend.platform.errors import ConflictError

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

NUMBER = "+12505550177"


def visit(**changes: Any) -> VisitRequest:
    details = {
        "service_id": "drain",
        "start": next_monday(10),
        "customer_name": "Sam Reed",
        "phone": None,
        "address": "12 Lake Road, Kelowna",
        "zone_id": None,
        "notes": "",
        "may_text": False,
    }
    return VisitRequest(**details | changes)


@pytest.fixture
def context(session_factory) -> ToolContext:
    return ToolContext(AgentName.RECEPTIONIST, session_factory)


# --- Looking up the times ------------------------------------------------------


async def test_the_times(context, calendar: MemoryCalendar) -> None:
    monday = next_monday(8).date()
    found = await look_up_times(
        context,
        TimesQuestion(service_id="drain", first_day=monday, last_day=monday),
    )
    assert [time["start"] for time in found["times"]] == [
        next_monday(hour).isoformat() for hour in (8, 10, 12, 14)
    ]
    assert found["times"][1]["say"] == (
        f"Monday {monday.day} {monday:%B %Y}, between 10:00 and 12:00"
    )
    assert found["there_are_more"] is False

    later = monday + timedelta(days=14)
    many = TimesQuestion(service_id="drain", first_day=monday, last_day=later)
    found = await look_up_times(context, many)
    assert (len(found["times"]), found["there_are_more"]) == (12, True)

    sunday = monday - timedelta(days=1)
    none = TimesQuestion(service_id="drain", first_day=sunday, last_day=sunday)
    assert "Nothing is free" in await look_up_times(context, none)


async def test_when_we_cannot_look_up_times(context, calendar, monkeypatch) -> None:
    monday = next_monday(8).date()
    question = TimesQuestion(service_id="drain", first_day=monday, last_day=monday)
    calendar.cannot_read = True
    with pytest.raises(ConflictError, match="does not answer now. Take a message"):
        await look_up_times(context, question)
    monkeypatch.setattr("backend.control.booking._find_times", None)
    with pytest.raises(ConflictError, match="not set up. Take a message"):
        await look_up_times(context, question)


# --- Booking -------------------------------------------------------------------


async def test_the_number_that_they_call_from(context, calendar) -> None:
    with pytest.raises(ConflictError, match="Ask for it"):
        await VisitBooker(uuid4(), None).book(context, visit())
    booked = ANSWERS[ActionStatus.CONFIRMED]
    assert await VisitBooker(uuid4(), NUMBER).book(context, visit()) == booked
    other = visit(phone="250-555-0133", start=next_monday(12))
    assert await VisitBooker(uuid4(), NUMBER).book(context, other) == booked
    first, second = calendar.events["one@x.com"]
    assert f"Phone: {NUMBER}" in first.description
    assert "Phone: 250-555-0133" in second.description


async def test_the_same_visit_twice_in_a_conversation(context, calendar) -> None:
    booker = VisitBooker(uuid4(), NUMBER)
    await booker.book(context, visit())
    # The model wrote the address in another way.
    again = await booker.book(context, visit(address="12 Lake Rd"))
    assert again == ANSWERS[ActionStatus.CONFIRMED]
    assert len(calendar.events["one@x.com"]) == 1
    # But a second visit at another time is possible.
    await booker.book(context, visit(start=next_monday(14)))
    assert len(calendar.events["one@x.com"]) == 2


async def test_two_messages_at_the_same_moment(context, calendar) -> None:
    """ "Yes" and "thanks", and both agents want to book. The address differs a little."""
    conversation_id = uuid4()
    booker = VisitBooker(conversation_id, NUMBER)
    answers = await asyncio.gather(
        booker.book(context, visit(address="12 Lake Rd")),
        booker.book(context, visit(address="12 Lake Road")),
        return_exceptions=True,
    )
    assert len(calendar.events["one@x.com"]) == 1
    booked = ANSWERS[ActionStatus.CONFIRMED]
    assert booked in answers
    [other] = [answer for answer in answers if answer != booked] or [booked]
    assert other == booked or "Do not book again" in str(other)


async def test_the_second_message_waits_for_the_first(
    context, calendar, session_factory
) -> None:
    booker = VisitBooker(uuid4(), NUMBER)
    first = asyncio.create_task(booker.book(context, visit()))
    await wait_for_a_request(session_factory)
    second = await booker.book(context, visit(address="12 Lake Rd"))
    assert second == await first == ANSWERS[ActionStatus.CONFIRMED]
    assert len(calendar.events["one@x.com"]) == 1


async def test_another_attempt_after_a_refused_one(context, calendar) -> None:
    booker = VisitBooker(uuid4(), NUMBER)
    with pytest.raises(ConflictError, match="Offer another time"):
        await booker.book(context, visit(start=next_monday(20)))
    assert await booker.book(context, visit()) == ANSWERS[ActionStatus.CONFIRMED]


async def test_the_other_answers(context, calendar, session_factory) -> None:
    conversation_id = uuid4()
    booker = VisitBooker(conversation_id, NUMBER)
    calendar.problem = CalendarUnavailableError()
    assert await booker.book(context, visit()) == NOT_CLEAR
    calendar.problem = None
    assert await booker.book(context, visit()) == NOT_CLEAR  # and never again
    async with session_factory() as session:
        await session.execute(text("DELETE FROM action_permissions"))
        await session.commit()
    waiting = await booker.book(context, visit(start=next_monday(12)))
    assert waiting == ANSWERS[ActionStatus.NEEDS_APPROVAL]
    assert calendar.events == {"one@x.com": []}

    with pytest.raises(ConflictError):
        await booker.book(context, visit(service_id="roof"))
    async with session_factory() as session:
        visits = await list_visits(session, conversation_id, None)
    # The refused one is not a visit.
    assert [one.status for one in visits] == ["not clear yet", "waits for the owner"]


async def test_the_caller_hangs_up_while_we_book(
    context, calendar, session_factory
) -> None:
    conversation_id = uuid4()
    booking = asyncio.create_task(
        VisitBooker(conversation_id, NUMBER).book(context, visit())
    )
    await wait_for_a_request(session_factory)
    booking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await booking
    async with asyncio.timeout(5):
        while (await requests(session_factory))[0].status != ActionStatus.CONFIRMED:
            await asyncio.sleep(0.01)
    assert len(calendar.events["one@x.com"]) == 1


async def wait_for_a_request(session_factory) -> None:
    async with asyncio.timeout(5):
        while not await requests(session_factory):
            await asyncio.sleep(0.002)


async def requests(session_factory) -> list[ActionRecord]:
    async with session_factory() as session:
        return list(await session.scalars(select(ActionRecord)))


# --- In a chat -----------------------------------------------------------------


class ToolUser:
    """A pretend model that uses tools. A text is the reply to the customer."""

    def __init__(self) -> None:
        self.says: list[Any] = []
        self.turns: list[dict[str, Any]] = []
        self.answers: list[Any] = []
        self.model = FunctionModel(self.answer, model_name="gpt-6.2-sol")

    async def answer(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        assert {tool.name for tool in info.function_tools} == {
            "find_times",
            "book_visit",
            "find_visits",
            "move_visit",
            "cancel_visit",
        }
        newest = messages[-1]
        assert isinstance(newest, ModelRequest)
        if len(messages) == 1:
            text = str(newest.parts[0].content)
            self.turns.append(json.loads(text[text.index("{") :]))
        self.answers += [
            part.content for part in newest.parts if isinstance(part, ToolReturnPart)
        ]
        says = self.says.pop(0)
        if isinstance(says, Exception):
            raise says
        if isinstance(says, str):
            reply = {"reply": says, "message_for_owner": None, "unknown": []}
            call = ToolCallPart("final_result", reply)
        else:
            call = ToolCallPart(*says)
        return ModelResponse(parts=[call], usage=RequestUsage(input_tokens=100))


@pytest.fixture
async def chat(login: Login, calendar, monkeypatch):
    """Write as a customer, in one conversation."""
    model = ToolUser()
    monkeypatch.setattr(app.state, "text_model", model.model)
    async with new_browser() as browser:
        details = {"email": "ana@example.com", "password": "correct horse battery"}
        assert (await browser.post("/auth/login", json=details)).is_success
        model.id = (await browser.post("/conversations")).json()["id"]

        async def write(text: str) -> str:
            address = f"/conversations/{model.id}/messages"
            answer = await browser.post(address, json={"text": text})
            assert answer.is_success, answer.text
            return answer.json()["reply"]

        model.write = write
        yield model


def book_in_chat() -> tuple[str, dict[str, Any]]:
    details = visit(phone="250-555-0177").model_dump(mode="json")
    return ("book_visit", details)


async def test_a_booking_in_a_chat(chat, calendar, session_factory) -> None:
    monday = next_monday(8).date().isoformat()
    question = {"service_id": "drain", "first_day": monday, "last_day": monday}
    chat.says = [("find_times", question), "Between 10 and 12?"]
    assert await chat.write("Can you clean my drain on Monday?") == "Between 10 and 12?"
    assert chat.answers[0]["times"][1]["start"] == next_monday(10).isoformat()

    chat.says = [book_in_chat(), "It is booked."]
    assert await chat.write("Yes") == "It is booked."
    assert chat.answers[1] == ANSWERS[ActionStatus.CONFIRMED]
    [event] = calendar.events["one@x.com"]
    assert event.title == "Drain cleaning: Sam Reed"
    [action] = await requests(session_factory)
    assert (action.target_id, action.agent) == (UUID(chat.id), "receptionist")

    # From now on, the receptionist knows about it.
    chat.says = ["You're welcome."]
    await chat.write("Thanks!")
    assert [turn["visits"] for turn in chat.turns[:2]] == [[], []]
    [known] = chat.turns[2]["visits"]
    assert (known["service_id"], known["status"]) == ("drain", "booked")
    assert known["start"].endswith("10:00")
    assert chat.turns[2]["has_phone_number"] is False


async def test_the_agent_fails_after_it_booked(chat, calendar, session_factory) -> None:
    """The customer gets no answer, so the owner must know about the visit."""
    chat.says = [book_in_chat(), RuntimeError("broken")]
    await chat.write("Yes, please book it")
    assert len(calendar.events["one@x.com"]) == 1
    async with session_factory() as session:
        [message] = await session.scalars(select(OwnerMessage))
    assert message.is_urgent
    assert "visit for drain on Monday" in message.text
    assert "(booked). The customer may not know about it." in message.text


# --- The examples --------------------------------------------------------------


async def test_an_example_can_check_the_details(chat, session_factory) -> None:
    from backend.assistant.agents.receptionist.agent import RECEPTIONIST

    async def problems(expected: dict[str, Any]) -> list[str]:
        chat.says = [book_in_chat(), "It is booked."]
        example = Example(
            name="books",
            message='{"text": "hi"}',
            tools={"book_visit": Expects(expected, "The visit is booked.")},
        )
        return await play(RECEPTIONIST, example, chat.model, session_factory)

    assert await problems({"service_id": "drain", "zone_id": None}) == []
    assert await problems({"service_id": "deep"}) == [
        "book_visit.service_id is 'drain', but expected 'deep'"
    ]
    assert await requests(session_factory) == []  # the real tool never ran
