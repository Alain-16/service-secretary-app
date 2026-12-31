"""Phone calls: what the caller hears, what is saved, and what happens if it fails."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from conftest import Login
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_rulebook import publish, rules, save, set_call_out_fee  # noqa: F401
from voice_server import PretendLine, VoiceServer

from backend.assistant.agents.receptionist.agent import DANGER, INSTRUCTIONS
from backend.assistant.agents.receptionist.prices import check_spoken_prices
from backend.assistant.agents.receptionist.voice import (
    INSTRUCTIONS as SPOKEN_INSTRUCTIONS,
)
from backend.assistant.evals.receptionist import RULES
from backend.assistant.harness.runners import voice
from backend.business_setup.contract import LiveRules
from backend.channels import calls
from backend.channels.models import Message, OwnerMessage
from backend.control.models import AgentRun

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

NOTE = {
    "name": "Sam Reed",
    "contact": "250-555-0177",
    "text": "Wants a visit on Tuesday.",
    "is_urgent": False,
}


async def wait_until(is_true: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not is_true():
            await asyncio.sleep(0.01)


class Call:
    """One pretend call, and everything that it left behind."""

    def __init__(self, session_factory: Any, server: VoiceServer, model: Any) -> None:
        self.session_factory = session_factory
        self.server = server
        self.model = model
        self.line = PretendLine()
        self.id: UUID | None = None

    @asynccontextmanager
    async def busy(self) -> AsyncIterator[None]:
        """The caller is on the line, and heard the greeting. Afterwards they hang up."""
        call = asyncio.create_task(
            calls.answer_call(self.session_factory, self.model, self.line)
        )
        await wait_until(lambda: bool(self.line.heard) or call.done())
        try:
            yield
        finally:
            await asyncio.sleep(0.1)
            self.line.hung_up.set()
            self.id = await asyncio.wait_for(call, 20)

    async def rows(self, table: Any) -> list[Any]:
        async with self.session_factory() as session:
            return list(await session.scalars(select(table).order_by(table.created_at)))

    async def lines(self) -> list[tuple[str, str]]:
        async with self.session_factory() as session:
            messages = await session.scalars(select(Message).order_by(Message.id))
            return [(message.sender.value, message.text) for message in messages]

    async def run(self) -> AgentRun:
        async with self.session_factory() as session:
            return (await session.scalars(select(AgentRun))).one()

    def told(self) -> list[str]:
        """The notes that our own code sent to the model during the call."""
        return [
            message["item"]["content"][0]["text"]
            for message in self.server.received
            if message["type"] == "conversation.item.create"
            and message["item"].get("role") == "system"
        ]


@pytest.fixture
async def call(
    session_factory: object, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Call]:
    async def get_rules(_session: object) -> LiveRules:
        return LiveRules(None, RULES)

    monkeypatch.setattr(calls, "get_live_rules", get_rules)
    server = VoiceServer()
    model = await server.start()
    yield Call(session_factory, server, model)
    await server.stop()


async def test_a_whole_call_is_saved_in_the_right_order(call: Call) -> None:
    call.server.says = ["Hi, this is Emma.", "It is 180 dollars.", "You're welcome."]
    async with call.busy():
        await call.server.hear("What does drain cleaning cost?")
        await call.server.hear("Thanks, bye.")
    assert await call.lines() == [
        ("receptionist", "Hi, this is Emma."),
        ("customer", "What does drain cleaning cost?"),
        ("receptionist", "It is 180 dollars."),
        ("customer", "Thanks, bye."),
        ("receptionist", "You're welcome."),
    ]
    assert len(call.line.heard) == 3 * 4800
    run = await call.run()
    assert (run.status, run.failure, run.steps) == ("finished", None, 3)
    assert run.dollars == Decimal("0.021600")  # 600 x 4 and 300 x 64, per million
    assert run.work_id == f"call-{call.id}"


async def test_what_was_said_is_saved_during_the_call(call: Call) -> None:
    async with call.busy():
        await call.server.hear("First.")
        await call.server.hear("Second.")
        await asyncio.sleep(0.2)
        during = await call.lines()
    assert ("customer", "First.") in during


async def test_the_model_gets_the_voice_the_rules_and_the_greeting(call: Call) -> None:
    async with call.busy():
        pass
    session = call.server.received[0]["session"]
    assert session["audio"]["output"]["voice"] == "marin"
    assert session["audio"]["input"]["turn_detection"]["type"] == "semantic_vad"
    assert "Your name: Emma" in session["instructions"]
    assert "Blue River Plumbing" in session["instructions"]
    [greeting] = call.told()
    assert "thanks for calling Blue River Plumbing" in greeting
    assert "AI assistant" in greeting and "written record" in greeting


async def test_a_message_for_the_owner_is_saved_at_once(call: Call) -> None:
    call.server.says = ["Hi.", NOTE, "I passed it on."]
    async with call.busy():
        await call.server.hear("Can somebody come on Tuesday?")
        await asyncio.sleep(0.3)
        [message] = await call.rows(OwnerMessage)
        assert (message.name, message.text) == ("Sam Reed", NOTE["text"])
    assert (await call.run()).tool_calls[0]["outcome"] == "done"


async def test_a_second_message_replaces_the_first(call: Call) -> None:
    second = {**NOTE, "name": None, "contact": None, "text": "Now wants Friday."}
    call.server.says = ["Hi.", NOTE, "Done.", second, "Done."]
    async with call.busy():
        await call.server.hear("Tuesday?")
        await asyncio.sleep(0.2)
        await call.server.hear("No, Friday.")
    [message] = await call.rows(OwnerMessage)
    assert (message.text, message.contact) == ("Now wants Friday.", "250-555-0177")


async def test_hanging_up_does_not_lose_a_message(call: Call, monkeypatch) -> None:
    save = calls.save_note

    async def save_slowly(*details: Any) -> None:
        await asyncio.sleep(0.5)
        await save(*details)

    monkeypatch.setattr(calls, "save_note", save_slowly)
    call.server.says = ["Hi.", NOTE, "Done."]
    async with call.busy():
        await call.server.hear("Tuesday please, bye!")
    assert len(await call.rows(OwnerMessage)) == 1


async def test_a_wrong_price_is_corrected_once_and_reported(call: Call) -> None:
    call.server.says = ["Hi.", "It is 100 dollars.", "Sorry, not 100 dollars but 180."]
    async with call.busy():
        await call.server.hear("What does drain cleaning cost?")
        await wait_until(lambda: len(call.told()) == 2)
        await asyncio.sleep(0.2)
    [_greeting, correction] = call.told()
    assert "not in the rules: 100" in correction
    run = await call.run()
    assert (run.status, run.failure) == ("failed", "bad_answer")
    # The call itself went well, so nobody has to call back.
    assert await call.rows(OwnerMessage) == []


async def test_what_nobody_understood_is_not_hidden(call: Call) -> None:
    async with call.busy():
        await call.server.hear(None)
    assert ("customer", "(could not be understood)") in await call.lines()


async def test_a_text_that_comes_very_late_keeps_its_place(call: Call) -> None:
    async with call.busy():
        slow = asyncio.create_task(call.server.hear("First.", seconds_late=0.5))
        await asyncio.sleep(0.2)
        await call.server.hear("Second.")
        await slow
        await call.server.hear("Third.")
    said = [text for sender, text in await call.lines() if sender == "customer"]
    assert said == ["First.", "Second.", "Third."]


async def test_hanging_up_while_a_line_is_saved(call: Call, monkeypatch) -> None:
    """The database is slow, and the caller hangs up in that moment."""
    commit = AsyncSession.commit
    is_saving = asyncio.Event()

    async def slow_commit(session: AsyncSession) -> None:
        is_mine = any(getattr(row, "text", "") == "Tuesday?" for row in session.new)
        await commit(session)
        if is_mine:
            is_saving.set()
            await asyncio.sleep(0.5)

    monkeypatch.setattr(AsyncSession, "commit", slow_commit)
    async with call.busy():
        await call.server.hear("Tuesday?")
        await call.server.hear("Hello?")
        await asyncio.wait_for(is_saving.wait(), 5)
    said = [text for sender, text in await call.lines() if sender == "customer"]
    assert said == ["Tuesday?", "Hello?"]


async def test_a_lost_connection_continues_the_call(call: Call) -> None:
    async with call.busy():
        await call.server.hear("What does drain cleaning cost?")
        await asyncio.sleep(0.2)
        await call.server.phone.close(1011)
        await wait_until(lambda: call.server.calls == 2)
        await asyncio.sleep(0.3)
        await call.server.hear("Are you still there?")
    lines = await call.lines()
    assert ("customer", "What does drain cleaning cost?") in lines
    assert ("customer", "Are you still there?") in lines
    assert (await call.run()).status == "finished"


async def test_a_failed_call_gives_the_owner_an_urgent_message(call: Call) -> None:
    await call.server.stop()
    call.id = await calls.answer_call(call.session_factory, call.model, call.line)
    [message] = await call.rows(OwnerMessage)
    assert message.is_urgent and message.text == calls.CALL_FAILED
    assert (await call.run()).failure == "model_unavailable"


async def test_a_failure_during_a_call_keeps_what_was_said(call: Call) -> None:
    call.server.says = ["Hi.", NOTE, "Done."]
    async with call.busy():
        await call.server.hear("Tuesday?")
        await asyncio.sleep(0.3)

        async def broken(_sound: bytes) -> None:
            raise OSError("the line is broken")

        call.line.play = broken
        await call.server.hear("Hello?")
    assert ("customer", "Tuesday?") in await call.lines()
    [message] = await call.rows(OwnerMessage)
    assert message.is_urgent and message.contact == "250-555-0177"
    assert message.text == f"{NOTE['text']}\n{calls.CALL_FAILED}"
    assert (await call.run()).failure == "broken"


async def test_a_switched_off_receptionist_does_not_answer(
    call: Call, login: Login
) -> None:
    ana: AsyncClient = await login("ana@example.com")
    stopped = await ana.post(
        "/agents/stop", json={"agent": "receptionist", "note": "test"}
    )
    assert stopped.is_success, stopped.text
    call.id = await calls.answer_call(call.session_factory, call.model, call.line)
    assert call.server.calls == 0
    assert (await call.run()).failure == "switched_off"


async def test_an_agent_that_never_finishes_does_not_block(
    call: Call, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice, "SECONDS_TO_FINISH", 0.2)

    async def save_forever(*_details: Any) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(calls, "save_note", save_forever)
    call.server.says = ["Hi.", NOTE]
    async with asyncio.timeout(8):
        async with call.busy():
            await call.server.hear("Tuesday?")


def test_writing_and_speaking_share_the_important_rules() -> None:
    assert DANGER in INSTRUCTIONS and DANGER in SPOKEN_INSTRUCTIONS
    for text in (INSTRUCTIONS, SPOKEN_INSTRUCTIONS):
        assert "never confirm it" in text and "{" not in text


def test_a_spoken_price_is_checked() -> None:
    assert check_spoken_prices(RULES, "That's 180 dollars, or $120 an hour.") is None
    assert "100" in check_spoken_prices(RULES, "It's a hundred, so 100 dollars.")
