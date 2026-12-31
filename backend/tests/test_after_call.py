"""After a call: the summary, the message for the owner, and the cost."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal
from functools import partial
from typing import Any

import pytest
from conftest import Login
from pydantic_ai import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text, update
from test_calls import NOTE
from test_phone_line import (  # noqa: F401
    CALL,
    NUMBER,
    Twilio,
    receive_sound,
    twilio,
)
from test_transfer import (  # noqa: F401
    allowed,
    ask_for_a_person,
    phone,
    ringing,
    tell,
)
from test_visits import MemoryCalendar, calendar, next_monday  # noqa: F401

from backend.channels.after_call import (
    NO_SUMMARY,
    SAID_NOTHING,
    end_lost_calls,
    summarize_call,
)
from backend.channels.models import (
    CallSession,
    CallTransfer,
    Conversation,
    Message,
    OwnerMessage,
    Sender,
)
from backend.control.models import ActionRecord, AgentRun, ExceptionCase
from backend.control.workflows import call_summary
from backend.control.workflows.engine import run_workflow_engine
from backend.entrypoints.worker import CONSUMERS, create_call_summarizer
from backend.platform.events.delivery import deliver_next, prepare_deliveries
from backend.platform.events.models import OutboxEvent
from backend.platform.settings import Settings

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

FOLLOW_UP = {
    "name": "Alan",
    "contact": None,
    "text": "Wants a drain cleaning. Hung up before giving a number.",
    "is_urgent": False,
}


class Writer:
    """A pretend model for the summary."""

    def __init__(self) -> None:
        self.follow_up: dict[str, Any] | None = FOLLOW_UP
        self.failures = 0
        self.received: list[str] = []
        self.model = FunctionModel(self.answer, model_name="gpt-6.2-sol")

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if self.failures:
            self.failures -= 1
            raise ModelAPIError("gpt", "Too busy")
        self.received.append(messages[-1].parts[-1].content)
        result = {
            "summary": "Asked about drains.",
            "follow_up": self.follow_up,
            "unknown": [],
        }
        return ModelResponse(parts=[ToolCallPart("final_result", result)])


Work = Callable[..., Awaitable[None]]


@pytest.fixture
def writer() -> Writer:
    return Writer()


@pytest.fixture
async def work(
    writer: Writer, test_database: str, session_factory: Any
) -> AsyncIterator[Work]:
    """The worker does everything that waits."""
    summarizer = partial(summarize_call, session_factory, writer.model)

    async def deliver() -> None:
        await prepare_deliveries(session_factory, CONSUMERS)
        while await deliver_next(session_factory, CONSUMERS):
            pass
        async with asyncio.timeout(20):
            while True:
                async with session_factory() as session:
                    busy = await session.scalar(
                        text(
                            "SELECT count(*) FROM dbos.workflow_status"
                            " WHERE status IN ('PENDING', 'ENQUEUED')"
                        )
                    )
                if not busy:
                    return
                await asyncio.sleep(0.05)

    async with run_workflow_engine(
        test_database, session_factory, [], None, summarizer
    ):
        yield deliver


async def hang_up(twilio: Twilio) -> None:
    async def is_over() -> bool:
        return all(call.ended_at for call in await twilio.rows(CallSession))

    async with asyncio.timeout(10):
        while not await is_over():
            await asyncio.sleep(0.05)


async def make_call(twilio: Twilio, *says: Any, hears: str | None = "A drain?") -> None:
    twilio.server.says = ["Hi.", *says]
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
        if hears:
            await twilio.server.hear(hears)
            await receive_sound(line, 800)
        await line.send(json.dumps({"event": "stop"}))
    await hang_up(twilio)


# --- The normal way -----------------------------------------------------------


async def test_a_caller_who_hangs_up_too_early_is_not_forgotten(
    twilio: Twilio, writer: Writer, work: Work, login: Login
) -> None:
    await make_call(twilio, "It is 180 dollars. What's your name?")
    assert await twilio.rows(OwnerMessage) == []  # this was the problem
    await work()

    [message] = await twilio.rows(OwnerMessage)
    assert (message.name, message.text) == ("Alan", FOLLOW_UP["text"])
    assert message.contact == NUMBER  # they never said it, but we know it
    [request] = writer.received
    assert "A drain?" in request and '"message_for_owner": null' in request

    owner = await login("owner@example.com")
    [call] = (await owner.get("/calls")).json()
    assert call["summary"] == "Asked about drains."
    assert call["started_at"] < call["ended_at"]
    # The call and its summary together. They have one ID, so we can add them up.
    runs = await twilio.rows(AgentRun)
    assert {run.agent for run in runs} == {"receptionist", "call_summary"}
    assert all(run.dollars > 0 for run in runs)
    assert Decimal(call["dollars"]) == sum(run.dollars for run in runs)


async def test_two_calls_have_their_own_cost(twilio: Twilio, login: Login) -> None:
    await make_call(twilio)
    CALL2 = CALL | {"CallSid": "CA2"}
    twilio.server.says = ["Hi.", "One.", "Two."]
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket(CALL2))
        await receive_sound(line, 800)
        await twilio.server.hear("One?")
        await receive_sound(line, 800)
        await twilio.server.hear("Two?")
        await receive_sound(line, 800)
        await line.send(json.dumps({"event": "stop"}))
    await hang_up(twilio)
    owner = await login("owner@example.com")
    newer, older = (await owner.get("/calls")).json()
    assert Decimal(newer["dollars"]) > Decimal(older["dollars"]) > 0


async def test_the_message_of_the_receptionist(
    twilio: Twilio, writer: Writer, work: Work
) -> None:
    """The agent sees it. Without something new, it stays as it is."""
    writer.follow_up = None
    await make_call(twilio, NOTE, "Noted.")
    await work()
    [message] = await twilio.rows(OwnerMessage)
    assert message.text == NOTE["text"] in writer.received[0]


async def test_urgent_stays_urgent(twilio: Twilio, writer: Writer, work: Work) -> None:
    await make_call(twilio, NOTE | {"is_urgent": True}, "Noted.")
    await work()
    [message] = await twilio.rows(OwnerMessage)
    assert message.is_urgent and message.text == FOLLOW_UP["text"]
    assert message.contact == NOTE["contact"]


async def test_nothing_was_said(twilio: Twilio, writer: Writer, work: Work) -> None:
    await make_call(twilio, hears=None)
    await work()
    [call] = await twilio.rows(CallSession)
    assert call.summary == SAID_NOTHING
    assert writer.received == [] and await twilio.rows(OutboxEvent) == []


# --- With a transfer ----------------------------------------------------------


async def test_a_person_took_the_call(
    twilio: Twilio, writer: Writer, work: Work, ringing: CallTransfer
) -> None:
    """The summary comes after "accept", so our own message is already gone."""
    await hang_up(twilio)
    await tell(twilio, ringing.id, "accept", Digits="1")
    await work()
    [call] = await twilio.rows(CallSession)
    assert call.summary and await twilio.rows(OwnerMessage) == []


async def test_a_summary_while_it_rings(
    twilio: Twilio, writer: Writer, work: Work, ringing: CallTransfer
) -> None:
    """The summary comes before "accept", and may not change our own message."""
    await hang_up(twilio)
    await work()
    [message] = await twilio.rows(OwnerMessage)
    assert "invoice" in message.text
    await tell(twilio, ringing.id, "accept", Digits="1")
    assert await twilio.rows(OwnerMessage) == []


async def test_the_caller_comes_back_and_gets_a_new_summary(
    twilio: Twilio, writer: Writer, work: Work, ringing: CallTransfer
) -> None:
    await hang_up(twilio)
    await work()
    connection = (await tell(twilio, ringing.id, "ended"))[0]
    ticket = connection.find("Stream/Parameter").attrib["value"]
    twilio.server.says = ["Sorry, nobody could answer.", "Okay."]
    async with twilio.open_line() as line:
        await twilio.start(line, ticket)
        await receive_sound(line, 800)
        [call] = await twilio.rows(CallSession)
        assert call.ended_at is None  # they are talking again
        await twilio.server.hear("Then on Friday.")
        await receive_sound(line, 800)
    await hang_up(twilio)
    await work()
    first, second = writer.received
    assert "Friday" in second and "Friday" not in first


# --- If something fails -------------------------------------------------------


async def test_it_tries_again_later(
    twilio: Twilio, writer: Writer, work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(call_summary, "SECONDS_TO_WAIT", (0.1, 0.1))
    writer.failures = 2
    await make_call(twilio, "Okay.")
    await work()
    [call] = await twilio.rows(CallSession)
    assert call.summary == "Asked about drains."
    [message] = await twilio.rows(OwnerMessage)
    assert message.name == "Alan"


@pytest.mark.parametrize("has_message", [False, True])
async def test_if_it_never_works_a_person_reads_the_call(
    twilio: Twilio,
    writer: Writer,
    work: Work,
    monkeypatch: pytest.MonkeyPatch,
    has_message: bool,
) -> None:
    monkeypatch.setattr(call_summary, "SECONDS_TO_WAIT", (0.1, 0.1))
    writer.failures = 99
    await make_call(twilio, *([NOTE] if has_message else []), "Okay.")
    await work()
    [call] = await twilio.rows(CallSession)
    assert call.summary == NO_SUMMARY
    [message] = await twilio.rows(OwnerMessage)
    assert message.text == (NOTE["text"] if has_message else NO_SUMMARY)
    assert message.is_urgent is not has_message
    assert message.contact == (NOTE["contact"] if has_message else NUMBER)
    [case] = await twilio.rows(ExceptionCase)
    assert case.agent == "call_summary"


async def test_a_crash_of_the_voice_process(
    session_factory: Any, twilio: Twilio, writer: Writer, work: Work
) -> None:
    async with session_factory() as session:
        for number in (1, 2):
            conversation = Conversation()
            session.add(conversation)
            await session.flush()
            session.add(
                CallSession(
                    conversation_id=conversation.id,
                    twilio_id=f"CA{number}",
                    caller_number=NUMBER,
                )
            )
            if number == 1:
                session.add(
                    Message(
                        conversation_id=conversation.id,
                        sender=Sender.CUSTOMER,
                        text="My drain is blocked.",
                    )
                )
        await session.commit()
        await session.execute(
            update(Message).values(created_at=text("now() - interval '2 hours'"))
        )
        await session.commit()
    for _ in range(2):  # a second start changes nothing
        async with session_factory() as session:
            await end_lost_calls(session)
    await work()
    lost, silent = sorted(await twilio.rows(CallSession), key=lambda c: c.twilio_id)
    [message] = await twilio.rows(Message)
    assert lost.ended_at == message.created_at and lost.summary
    assert silent.ended_at == silent.started_at and silent.summary == SAID_NOTHING
    assert len(writer.received) == 1


async def test_dbos_never_saves_what_the_customer_said(
    twilio: Twilio, work: Work, session_factory: Any
) -> None:
    await make_call(twilio, "Okay.", hears="A very secret drain.")
    await work()
    async with session_factory() as session:
        for table in ("workflow_status", "operation_outputs"):
            rows = await session.execute(text(f"SELECT t::text FROM dbos.{table} t"))
            assert "secret drain" not in str(rows.all())
        events = await session.execute(text("SELECT payload::text FROM outbox_events"))
        assert events.all() == [("{}",)]


def test_without_a_key_there_is_no_summarizer(session_factory: Any) -> None:
    settings = Settings().model_copy(update={"openai_api_key": None})
    assert create_call_summarizer(settings, session_factory) is None


async def test_a_call_does_not_need_the_worker(twilio: Twilio) -> None:
    """Without a worker, a call works as always, and the event waits."""
    await make_call(twilio, "Okay.")
    [event] = await twilio.rows(OutboxEvent)
    assert event.event_type == "CallEnded" and event.prepared_at is None


# --- A visit that was booked in the call ---------------------------------------


async def test_a_booking_in_a_call(
    twilio: Twilio, calendar: MemoryCalendar, writer: Writer, work: Work
) -> None:
    writer.follow_up = None
    details = {
        "service_id": "drain",
        "start": next_monday(10).isoformat(),
        "customer_name": "Sam Reed",
        "phone": None,
        "address": "12 Lake Road, Kelowna",
        "zone_id": None,
        "notes": "",
        "may_text": False,
    }
    await make_call(twilio, details, "It is booked.", hears="Yes, book it.")
    [event] = calendar.events["one@x.com"]
    assert f"Phone: {NUMBER}" in event.description
    [call] = await twilio.rows(CallSession)
    [action] = await twilio.rows(ActionRecord)
    assert (action.status, action.target_id) == ("confirmed", call.conversation_id)
    told = json.dumps(twilio.server.received)
    assert "Do we know the number that they call from: yes" in told
    assert "The visit is booked." in told

    # Whoever writes the summary knows it for certain, and not only from the text.
    await work()
    assert '"status":"booked"' in writer.received[0].replace(": ", ":")
    assert await twilio.rows(OwnerMessage) == []
