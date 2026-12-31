"""Text messages: receiving, answering, confirming a visit, and a customer who stops."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import Login
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select, text, update
from test_phone_line import NUMBER, Twilio, twilio  # noqa: F401
from test_visits import MemoryCalendar, calendar, next_monday  # noqa: F401
from twilio.base.exceptions import TwilioRestException

from backend.business_setup.contract import Action, AgentName
from backend.business_setup.permissions import grant
from backend.channels.messaging import receiving
from backend.channels.messaging.answering import NOT_READ, NOT_SENT, TextDesk
from backend.channels.messaging.confirmation import VisitConfirmer
from backend.channels.messaging.router import router as texts_router
from backend.channels.messaging.sms import (
    SmsSender,
    TextRefusedError,
)
from backend.channels.models import Conversation, Message, OwnerMessage, TextThread
from backend.control.contract import (
    ActionRequest,
    ActionStatus,
    AgentActor,
    submit_action,
)
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.control.models import ActionRecord
from backend.control.workflows import texting
from backend.control.workflows.engine import run_workflow_engine
from backend.entrypoints.text_messages import register_texting
from backend.entrypoints.worker import CONSUMERS
from backend.platform.events.delivery import deliver_next, prepare_deliveries
from backend.platform.events.models import OutboxEvent
from backend.platform.identity.models import Role, User
from backend.platform.phone_numbers import read_phone_number

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

OUR_NUMBER = "+12505550100"


class FakeTwilio:
    """The part of Twilio's library that sends a text."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.problems: list[Exception] = []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, to: str, from_: str, body: str) -> Any:
        assert from_ == OUR_NUMBER
        if self.problems:
            raise self.problems.pop(0)
        self.sent.append((to, body))
        return SimpleNamespace(sid=f"SM-out-{uuid4()}")


def refused(code: int = 21610, status: int = 400) -> TwilioRestException:
    return TwilioRestException(status, "/Messages", code=code)


class Chat:
    """A customer with a phone, our webhook, and the worker."""

    def __init__(self, twilio: Twilio, factory: Any) -> None:
        self.twilio = twilio
        self.session_factory = factory
        self.sms = FakeTwilio()
        self.says: list[Any] = []
        self.seen: list[str] = []
        self.work: Callable[[], Awaitable[None]] | None = None
        self.model = FunctionModel(self.think, model_name="gpt-6.2-sol")
        self.desk = TextDesk(factory, self.model, SmsSender(self.sms, OUR_NUMBER))

    async def think(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        self.newest = messages[-1]
        if len(messages) == 1:
            self.seen.append(str(messages[0].parts[0].content))
        says = self.says.pop(0) if self.says else "Okay."
        if isinstance(says, Exception):
            raise says
        if isinstance(says, str):
            says = {"reply": says, "message_for_owner": None, "unknown": []}
        name = "book_visit" if "customer_name" in says else "final_result"
        if "tool" in says:
            says = dict(says)
            name = says.pop("tool")
        return ModelResponse(
            parts=[ToolCallPart(name, says)], usage=RequestUsage(input_tokens=100)
        )

    async def receive(self, body: str, **changes: str) -> None:
        form = {
            "MessageSid": f"SM-{uuid4()}",
            "From": NUMBER,
            "To": OUR_NUMBER,
            "Body": body,
            "NumMedia": "0",
        }
        answer = await self.twilio.ask(form | changes, path="/texts/incoming")
        assert (answer.status_code, answer.text) == (200, "<Response/>")

    async def write(self, body: str, **changes: str) -> None:
        await self.receive(body, **changes)
        await self.work()

    async def rows(self, table: Any) -> list[Any]:
        async with self.session_factory() as session:
            return list(await session.scalars(select(table)))

    async def notes(self) -> list[OwnerMessage]:
        return await self.rows(OwnerMessage)

    async def wait_hours(self, hours: int) -> None:
        async with self.session_factory() as session:
            earlier = Message.created_at - timedelta(hours=hours)
            await session.execute(update(Message).values(created_at=earlier))
            await session.commit()


@pytest.fixture
async def chat(
    twilio: Twilio,
    calendar: MemoryCalendar,
    session_factory: Any,
    test_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Chat]:
    twilio.app.include_router(texts_router)
    chat = Chat(twilio, session_factory)
    monkeypatch.setattr(texting, "SECONDS_TO_WAIT", (0.01, 0.01))
    monkeypatch.setitem(
        REGISTERED_ACTIONS,
        Action.SEND_CONFIRMATION,
        VisitConfirmer(chat.desk.sender).create_action(),
    )
    async with session_factory() as session:
        user = await session.scalar(select(User))
        await grant(session, user, Action.SEND_CONFIRMATION, AgentName.RECEPTIONIST)

    async def work() -> None:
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
                waiting = [
                    event
                    for event in await chat.rows(OutboxEvent)
                    if event.prepared_at is None
                ]
                if waiting:
                    await prepare_deliveries(session_factory, CONSUMERS)
                    while await deliver_next(session_factory, CONSUMERS):
                        pass
                elif not busy:
                    return
                await asyncio.sleep(0.03)

    chat.work = work
    async with run_workflow_engine(
        test_database, session_factory, [], None, None, chat.desk
    ):
        yield chat


def booking(**changes: Any) -> dict[str, Any]:
    return {
        "service_id": "drain",
        "start": next_monday(10).isoformat(),
        "customer_name": "Sam Reed",
        "phone": None,
        "address": "12 Lake Road, Kelowna",
        "zone_id": None,
        "notes": "",
        "may_text": True,
    } | changes


# --- A chat --------------------------------------------------------------------


async def test_a_customer_gets_an_answer(chat: Chat) -> None:
    chat.says = ["Yes, we do.", "On Monday."]
    await chat.write("Do you clean drains?")
    await chat.write("When?")
    assert chat.sms.sent == [
        (
            NUMBER,
            "This is Emma, the AI assistant. Reply STOP to get no more texts.\n\n"
            "Yes, we do.",
        ),
        (NUMBER, "On Monday."),  # the greeting comes only once
    ]
    # One conversation, and the receptionist knows that we have the number.
    [thread] = await chat.rows(TextThread)
    assert "Do you clean drains?" in chat.seen[1]
    assert '"has_phone_number":true' in chat.seen[1].replace(": ", ":")
    # We save the same text that the customer reads.
    saved = await chat.rows(Message)
    assert saved[1].text == chat.sms.sent[0][1]
    assert all(message.twilio_id for message in saved)
    [first, _second] = await chat.rows(OutboxEvent)
    assert first.correlation_id == thread.conversation_id


async def test_twilio_sends_the_same_text_twice(chat: Chat) -> None:
    await chat.receive("Hello", MessageSid="SM1")
    await chat.receive("Hello", MessageSid="SM1")
    await chat.work()
    assert len(chat.sms.sent) == 1


async def test_two_first_texts_at_the_same_moment(chat: Chat) -> None:
    await asyncio.gather(chat.receive("Hello"), chat.receive("Are you there?"))
    await chat.work()
    assert len(await chat.rows(TextThread)) == 1
    # The answer to the newest text is the answer to both.
    assert 1 <= len(chat.sms.sent) <= 2


async def test_only_twilio_may_use_the_address(chat: Chat) -> None:
    form = {"MessageSid": "SM1", "From": NUMBER, "Body": "Hello"}
    answer = await chat.twilio.ask(form, signature="wrong", path="/texts/incoming")
    assert answer.status_code == 403
    assert await chat.rows(Message) == []


async def test_a_picture(chat: Chat) -> None:
    await chat.write("", NumMedia="1")
    assert receiving.PICTURE in chat.seen[0]


@pytest.mark.parametrize("sender", ["72975", "BANK", ""])
async def test_we_never_answer_a_company(chat: Chat, sender: str) -> None:
    await chat.write("Your code is 1234", From=sender)
    assert (chat.sms.sent, await chat.rows(Message)) == ([], [])


@pytest.mark.parametrize("word", ["STOP", "stop.", " Cancel ", "HELP", "Start"])
async def test_words_that_twilio_answers(chat: Chat, word: str) -> None:
    await chat.write(word)
    assert (chat.sms.sent, chat.seen, await chat.notes()) == ([], [], [])


async def test_a_sentence_with_stop_is_a_normal_text(chat: Chat) -> None:
    await chat.write("Can you stop the leak?")
    assert len(chat.sms.sent) == 1


async def test_only_cancel_from_a_customer_with_a_visit(chat: Chat) -> None:
    chat.says = [booking(), "It is booked."]
    await chat.write("Yes, book it")
    await chat.write("CANCEL")
    assert len(chat.sms.sent) == 1
    [note] = await chat.notes()
    assert note.text == receiving.ONLY_CANCEL
    assert note.is_urgent and note.contact == NUMBER


async def test_two_machines_do_not_answer_each_other_forever(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(receiving, "TEXTS_PER_DAY", 3)
    for number in range(6):
        await chat.write(f"Automatic answer {number}")
    assert len(chat.sms.sent) == 3
    [note] = await chat.notes()
    assert note.text == receiving.TOO_MANY
    await chat.wait_hours(25)
    await chat.write("Hello again")
    assert len(chat.sms.sent) == 4


async def test_after_a_long_time_it_is_a_new_conversation(chat: Chat) -> None:
    await chat.write("Hello")
    await chat.wait_hours(24 * 59)
    await chat.write("Hello again")
    assert len(await chat.rows(TextThread)) == 1
    await chat.wait_hours(24 * 61)
    await chat.write("Hello after months")
    assert len(await chat.rows(TextThread)) == 2


# --- If sending does not work ---------------------------------------------------


async def test_twilio_has_a_short_problem(chat: Chat) -> None:
    chat.sms.problems = [refused(20500, 500), ConnectionError()]
    await chat.write("Hello")
    assert len(chat.sms.sent) == 1
    assert await chat.notes() == []


@pytest.mark.parametrize(
    "problems", [[refused(21614)], [ConnectionError(), refused(0, 503), OSError()]]
)
async def test_a_text_that_cannot_be_sent(chat: Chat, problems: list) -> None:
    chat.sms.problems = list(problems)
    chat.says = ["We open at 8."]
    await chat.write("When do you open?")
    assert (chat.sms.sent, chat.sms.problems) == ([], [])
    [note] = await chat.notes()
    assert note.text.startswith(NOT_SENT) and note.text.endswith("We open at 8.")
    assert note.is_urgent and note.contact == NUMBER


async def test_a_crash_between_saving_and_sending(chat: Chat) -> None:
    """The step runs again. It must send the saved reply, and not write a new one."""
    chat.says = ["First answer.", "Second answer."]
    await chat.receive("Hello")
    [message] = await chat.rows(Message)
    first = await chat.desk.answer(message.id)
    again = await chat.desk.answer(message.id)
    assert first == again
    assert await chat.desk.send(first, False) and await chat.desk.send(first, False)
    assert len(chat.sms.sent) == 1


# --- Confirming a visit ----------------------------------------------------------


async def book_by_phone(chat: Chat, **changes: Any) -> UUID:
    """What the receptionist does in a call. Returns the ID of the visit."""
    async with chat.session_factory() as session:
        conversation = Conversation()
        session.add(conversation)
        await session.commit()
    request = ActionRequest(
        key=str(uuid4()),
        action=Action.RESERVE_APPOINTMENT,
        target_id=conversation.id,
        input=booking(phone="250-555-0177") | changes,
    )
    actor = AgentActor(AgentName.RECEPTIONIST)
    result = await submit_action(chat.session_factory, actor, request)
    await chat.work()
    return result.action_id


async def test_a_confirmation_after_a_call(chat: Chat) -> None:
    visit_id = await book_by_phone(chat)
    monday = next_monday(10)
    [(number, body)] = chat.sms.sent
    assert number == "+12505550177"
    assert body == (
        "Your visit is booked.\n"
        "Drain cleaning\n"
        f"Monday {monday.day} {monday:%B}, we arrive between 10:00 and 12:00\n"
        "12 Lake Road, Kelowna\n"
        "Questions? Reply to this text. Reply STOP to get no more texts."
    )
    # If the customer answers, the receptionist knows the visit.
    await chat.write("Can I pay with a card?", From="+12505550177")
    assert '"status":"booked"' in chat.seen[0].replace(": ", ":")
    assert "Your visit is booked" in chat.seen[0]
    assert not chat.sms.sent[1][1].startswith("This is Emma")
    actions = {row.action: row for row in await chat.rows(ActionRecord)}
    assert actions["send_confirmation"].target_id == visit_id
    assert actions["send_confirmation"].status is ActionStatus.CONFIRMED


@pytest.mark.parametrize(
    "changes", [{"may_text": False}, {"phone": "ask my wife"}, {"start": "taken"}]
)
async def test_no_confirmation(chat: Chat, changes: dict) -> None:
    if "start" in changes:
        changes = {"start": next_monday(20).isoformat()}  # it was never booked
    await book_by_phone(chat, **changes)
    assert chat.sms.sent == []
    if changes.get("may_text") is False:
        # We do not even ask for it, so the owner sees no refused request.
        assert [row.action for row in await chat.rows(ActionRecord)] == [
            "reserve_appointment"
        ]


async def test_a_booking_in_a_chat_needs_no_second_text(chat: Chat) -> None:
    chat.says = [booking(), "It is booked."]
    await chat.write("Yes, book it")
    [(_number, body)] = chat.sms.sent
    assert body.endswith("It is booked.")


async def test_the_owner_approves_it_later(
    chat: Chat, calendar: MemoryCalendar, login: Login, monkeypatch
) -> None:
    async with chat.session_factory() as session:
        await session.execute(
            text("DELETE FROM action_permissions WHERE action = 'reserve_appointment'")
        )
        await session.commit()
    chat.says = [booking(), "The owner must approve it."]
    await chat.write("Yes, book it")
    assert len(chat.sms.sent) == 1
    [action] = await chat.rows(ActionRecord)
    assert action.status is ActionStatus.NEEDS_APPROVAL

    owner = await login("eva@example.com")
    approved = await owner.post(f"/approvals/{action.id}/approve")
    assert approved.is_success, approved.text
    await chat.work()
    assert len(calendar.events["one@x.com"]) == 1
    assert "visit is booked" in chat.sms.sent[1][1]


async def test_the_customer_wrote_stop_before(chat: Chat) -> None:
    chat.sms.problems = [refused()]
    await book_by_phone(chat)
    [_visit, confirmation] = sorted(
        await chat.rows(ActionRecord), key=lambda row: row.created_at
    )
    assert confirmation.status is ActionStatus.FAILED
    # Nothing was sent, so nothing is in the conversation.
    assert (await chat.rows(Message), await chat.rows(TextThread)) == ([], [])


# --- A customer stops writing ------------------------------------------------------


async def review(chat: Chat) -> int:
    count = 0
    while await chat.desk.review_quiet_chat():
        count += 1
    return count


def follow_up(words: str | None) -> dict[str, Any]:
    note = {"name": None, "contact": None, "text": words, "is_urgent": False}
    return {"summary": "x", "follow_up": note if words else None, "unknown": []}


async def test_a_customer_who_stops_in_the_middle(chat: Chat) -> None:
    await chat.write("Can you come on Monday?")
    assert await review(chat) == 0  # they may still answer
    await chat.wait_hours(3)
    chat.says = [follow_up("Wants a visit on Monday.")]
    assert await review(chat) == 1
    [note] = await chat.notes()
    assert (note.text, note.contact) == ("Wants a visit on Monday.", NUMBER)
    assert '"channel":"text"' in chat.seen[-1].replace(": ", ":")
    # Each chat is read once, until the customer writes again.
    assert await review(chat) == 0
    await chat.write("Hello?")
    await chat.wait_hours(3)
    chat.says = [follow_up(None)]
    assert await review(chat) == 1


async def test_a_confirmation_alone_needs_no_agent(chat: Chat) -> None:
    await book_by_phone(chat)
    await chat.wait_hours(3)
    seen = len(chat.seen)
    assert await review(chat) == 1
    assert (len(chat.seen), await chat.notes()) == (seen, [])
    assert await review(chat) == 0


async def test_the_review_fails(chat: Chat) -> None:
    await chat.write("Can you come on Monday?")
    await chat.wait_hours(3)
    chat.says = [RuntimeError("broken")]
    assert await review(chat) == 1
    [note] = await chat.notes()
    assert note.text == NOT_READ


async def test_the_timer(chat: Chat) -> None:
    await chat.write("Can you come on Monday?")
    await chat.wait_hours(3)
    chat.says = [follow_up("Wants a visit.")]
    await texting.review_quiet_chats(next_monday(8), None)
    assert [note.text for note in await chat.notes()] == ["Wants a visit."]


# --- Small parts --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "number"),
    [
        ("250-555-0177", "+12505550177"),
        ("(250) 555 0177", "+12505550177"),
        ("1 250 555 0177", "+12505550177"),
        ("+44 20 7946 0958", "+442079460958"),
        ("555-0177", None),
        ("sam@example.com", None),
        ("+12", None),
    ],
)
def test_phone_numbers(written: str, number: str | None) -> None:
    assert read_phone_number(written) == number


async def test_a_long_text_and_a_refused_one() -> None:
    twilio = FakeTwilio()
    sender = SmsSender(twilio, OUR_NUMBER)
    await sender.send(NUMBER, "x" * 2000)
    assert len(twilio.sent[0][1]) == 1600
    twilio.problems = [refused(), refused(20429, 429)]
    with pytest.raises(TextRefusedError):
        await sender.send(NUMBER, "Hello")
    with pytest.raises(TwilioRestException):  # too many at once, so try it later
        await sender.send(NUMBER, "Hello")


def test_only_with_a_number_of_our_own(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import SecretStr

    monkeypatch.setitem(REGISTERED_ACTIONS, Action.SEND_CONFIRMATION, None)
    settings = SimpleNamespace(
        twilio_account_sid="AC1",
        twilio_auth_token=SecretStr("x"),
        twilio_phone_number=None,
    )
    assert register_texting(settings) is None
    assert REGISTERED_ACTIONS[Action.SEND_CONFIRMATION] is None
    settings.twilio_phone_number = OUR_NUMBER
    assert register_texting(settings).our_number == OUR_NUMBER
    assert REGISTERED_ACTIONS[Action.SEND_CONFIRMATION] is not None


async def test_who_sees_the_texts(chat: Chat, login: Login) -> None:
    await chat.write("Hello")
    boss = await login("boss@example.com", Role.ADMINISTRATOR)
    [shown] = (await boss.get("/texts")).json()
    assert shown["customer_number"] == NUMBER
    address = f"/conversations/{shown['conversation_id']}/messages"
    assert len((await boss.get(address)).json()) == 2
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert (await tom.get("/texts")).status_code == 403
