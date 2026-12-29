"""Conversations: what is saved, what the receptionist sees, and what the owner gets."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
from conftest import Login
from httpx2 import AsyncClient
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select
from test_rulebook import publish, rules, save, set_call_out_fee  # noqa: F401

from backend.channels import conversations
from backend.channels.conversations import SORRY
from backend.channels.models import OwnerMessage
from backend.control.models import AgentRun
from backend.entrypoints.api import app
from backend.platform.identity.models import Role

# The fixture imported above is used as an argument with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

NOTE = {
    "name": "Sam Reed",
    "contact": "250-555-0177",
    "text": "Wants a visit on Tuesday.",
    "is_urgent": False,
}


class PretendReceptionist:
    """A pretend model. "says" has what it answers; "turns" what it received."""

    def __init__(self) -> None:
        self.says: list[Any] = []
        self.turns: list[dict[str, Any]] = []
        self.model = FunctionModel(self.answer, model_name="gpt-6.2-sol")

    async def answer(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        text = str(messages[0].parts[0].content)
        self.turns.append(json.loads(text[text.index("{") :]))
        says = self.says.pop(0) if self.says else "Hello!"
        if callable(says):
            says = await says()
        if isinstance(says, str):
            says = {"reply": says, "message_for_owner": None}
        return ModelResponse(
            parts=[ToolCallPart("final_result", {"unknown": []} | says)],
            usage=RequestUsage(input_tokens=100),
        )


@pytest.fixture
def receptionist(session_factory: object) -> PretendReceptionist:
    pretend = PretendReceptionist()
    app.state.text_model = pretend.model
    return pretend


@pytest.fixture
async def ana(login: Login) -> AsyncClient:
    return await login("ana@example.com")


Write = Callable[[str], Awaitable[Any]]


@pytest.fixture
async def chat(ana: AsyncClient, receptionist: PretendReceptionist) -> str:
    """The address of a new conversation."""
    started = await ana.post("/conversations")
    assert started.status_code == 201
    return f"/conversations/{started.json()['id']}/messages"


@pytest.fixture
def write(ana: AsyncClient, chat: str) -> Write:
    async def write_as_customer(text: str) -> Any:
        answer = await ana.post(chat, json={"text": text})
        assert answer.status_code == 200, answer.text
        return answer.json()["reply"]

    return write_as_customer


async def owner_messages(browser: AsyncClient) -> list[dict[str, Any]]:
    return (await browser.get("/owner-messages")).json()


async def test_it_sees_the_whole_conversation(
    write: Write, ana: AsyncClient, chat: str, receptionist: PretendReceptionist
) -> None:
    receptionist.says = ["Yes, we do.", "That too."]
    assert await write("Do you clean drains?") == "Yes, we do."
    assert await write("  And repair leaks?  ") == "That too."

    seen = [(m["sender"], m["text"]) for m in receptionist.turns[1]["conversation"]]
    assert seen == [
        ("customer", "Do you clean drains?"),
        ("receptionist", "Yes, we do."),
        ("customer", "And repair leaks?"),
    ]
    saved = (await ana.get(chat)).json()
    assert [(m["sender"], m["text"]) for m in saved] == [
        *seen,
        ("receptionist", "That too."),
    ]


async def test_conversations_do_not_mix(
    write: Write, ana: AsyncClient, receptionist: PretendReceptionist
) -> None:
    await write("I am Sam")
    other = (await ana.post("/conversations")).json()["id"]
    await ana.post(f"/conversations/{other}/messages", json={"text": "I am Kim"})
    assert [m["text"] for m in receptionist.turns[1]["conversation"]] == ["I am Kim"]


async def test_a_new_price_counts_from_the_next_message(
    write: Write,
    ana: AsyncClient,
    chat: str,
    rules: dict[str, Any],
    receptionist: PretendReceptionist,
) -> None:
    await write("Hello")  # nothing is published yet
    first = await save(ana, set_call_out_fee(rules, "120.00"))
    assert await publish(ana, first) == 204
    await write("What is the fee?")
    second = await save(ana, set_call_out_fee(rules, "135.00"), based_on=first)
    assert await publish(ana, second) == 204
    await write("And now?")

    none, old, new = receptionist.turns
    assert (none["rules"]["fees"], none["local_time"]) == ([], None)
    assert old["rules"]["fees"][0]["amount"] == "120.00"
    assert new["rules"]["fees"][0]["amount"] == "135.00"
    assert new["local_time"].split()[0].endswith("day")

    saved = (await ana.get(chat)).json()
    versions = [m["rules_version"] for m in saved if m["sender"] == "receptionist"]
    assert versions == [None, first, second]


async def test_one_message_for_the_owner_that_gets_complete(
    write: Write, ana: AsyncClient, receptionist: PretendReceptionist
) -> None:
    longer = NOTE | {"name": None, "contact": None, "text": "Tuesday at 10."}
    receptionist.says = [
        {"reply": "I passed it on.", "message_for_owner": NOTE},
        {"reply": "Thanks.", "message_for_owner": longer},
        "Bye!",
    ]
    for text in ("Tuesday? Sam Reed, 250-555-0177", "At 10", "Thanks"):
        await write(text)

    assert [turn["message_for_owner"] for turn in receptionist.turns] == [
        None,
        NOTE,
        NOTE | {"text": "Tuesday at 10."},
    ]
    [message] = await owner_messages(ana)
    # The agent forgot to repeat the phone number, but we did not lose it.
    assert (message["contact"], message["text"]) == ("250-555-0177", "Tuesday at 10.")


async def test_done_and_then_something_new(
    write: Write, ana: AsyncClient, receptionist: PretendReceptionist, session_factory
) -> None:
    receptionist.says = [{"reply": "OK", "message_for_owner": NOTE}] * 2
    await write("Tuesday?")
    [first] = await owner_messages(ana)
    done = f"/owner-messages/{first['id']}/done"
    assert [(await ana.post(done)).status_code for _ in range(2)] == [204, 409]
    assert await owner_messages(ana) == []

    await write("And Friday?")
    assert receptionist.turns[1]["message_for_owner"] is None
    [second] = await owner_messages(ana)
    assert second["id"] != first["id"]
    async with session_factory() as session:
        rows = (await session.scalars(select(OwnerMessage))).all()
        assert sorted(row.done_by is None for row in rows) == [False, True]


async def test_urgent_messages_come_first(
    ana: AsyncClient, receptionist: PretendReceptionist
) -> None:
    for text, urgent in (("first", False), ("second", False), ("leak", True)):
        note = NOTE | {"text": text, "is_urgent": urgent}
        receptionist.says = [{"reply": "OK", "message_for_owner": note}]
        chat = (await ana.post("/conversations")).json()["id"]
        await ana.post(f"/conversations/{chat}/messages", json={"text": "Hi"})
    texts = [message["text"] for message in await owner_messages(ana)]
    assert texts == ["leak", "first", "second"]


# --- When something goes wrong ------------------------------------------------


async def test_a_failure_still_reaches_the_customer_and_a_person(
    write: Write, ana: AsyncClient, receptionist: PretendReceptionist
) -> None:
    async def crash() -> None:
        raise RuntimeError("broken")

    receptionist.says = [{"reply": "OK", "message_for_owner": NOTE}, crash]
    await write("Tuesday?")
    assert await write("My cellar is full of water!") == SORRY
    [message] = await owner_messages(ana)
    assert message["is_urgent"] and message["contact"] == "250-555-0177"
    assert NOTE["text"] in message["text"]
    assert "My cellar is full of water!" in message["text"]
    assert len((await ana.get("/exceptions")).json()) == 1


async def test_when_the_receptionist_is_switched_off(
    write: Write, ana: AsyncClient, receptionist: PretendReceptionist
) -> None:
    await ana.post("/agents/stop", json={"agent": "receptionist", "note": "Wrong"})
    assert await write("Hello?") == SORRY
    assert receptionist.turns == []
    assert "Hello?" in (await owner_messages(ana))[0]["text"]


async def test_the_customer_writes_again_before_the_answer(
    write: Write, ana: AsyncClient, chat: str, receptionist: PretendReceptionist
) -> None:
    started, may_answer = asyncio.Event(), asyncio.Event()

    async def slow() -> dict[str, Any]:
        started.set()
        await may_answer.wait()
        return {"reply": "Too late", "message_for_owner": NOTE | {"text": "old"}}

    receptionist.says = [slow, {"reply": "Both", "message_for_owner": NOTE}]
    first = asyncio.create_task(write("I need a visit"))
    await started.wait()
    # The first one is still busy, and does not block the second.
    assert await asyncio.wait_for(write("on Tuesday"), 10) == "Both"
    may_answer.set()
    assert await first is None

    texts = [message["text"] for message in (await ana.get(chat)).json()]
    assert texts == ["I need a visit", "on Tuesday", "Both"]
    assert [m["text"] for m in await owner_messages(ana)] == [NOTE["text"]]


async def test_a_crash_does_not_lose_the_message(
    ana: AsyncClient, chat: str, write: Write, receptionist, monkeypatch
) -> None:
    async def stop(*details: Any) -> None:
        raise SystemError("the power failed")

    with monkeypatch.context() as patch:
        patch.setattr(conversations, "ask_receptionist", stop)
        with pytest.raises(SystemError):
            await ana.post(chat, json={"text": "First"})
    await write("Second")
    seen = [m["text"] for m in receptionist.turns[0]["conversation"]]
    assert seen == ["First", "Second"]


async def test_a_long_conversation(
    write: Write, ana: AsyncClient, chat: str, receptionist, monkeypatch
) -> None:
    monkeypatch.setattr(conversations, "MESSAGES_TO_READ", 3)
    for text in ("1", "2", "3"):
        await write(text)
    seen = [m["text"] for m in receptionist.turns[-1]["conversation"]]
    assert seen == ["2", "Hello!", "3"]
    assert len((await ana.get(chat)).json()) == 6


async def test_no_connection_is_held_while_the_model_thinks(
    write: Write, receptionist: PretendReceptionist
) -> None:
    in_use = []

    async def look() -> dict[str, Any]:
        in_use.append(app.state.engine.pool.checkedout())
        return {"reply": "OK", "message_for_owner": None}

    receptionist.says = [look]
    await write("Hello")
    assert in_use == [0]


# --- Who may use it -----------------------------------------------------------


async def test_who_may_use_it(
    login: Login, visitor: AsyncClient, chat: str, receptionist
) -> None:
    tom = await login("tom@example.com", Role.TECHNICIAN)
    eva = await login("eva@example.com", Role.ADMINISTRATOR)
    for browser, code in ((visitor, 401), (tom, 403), (eva, 200)):
        assert (await browser.post(chat, json={"text": "Hi"})).status_code == code
        assert (await browser.get(chat)).status_code == code
        assert (await browser.get("/owner-messages")).status_code == code
    assert len(receptionist.turns) == 1


async def test_wrong_requests(ana: AsyncClient, chat: str, receptionist) -> None:
    for text in ("", "   ", "x" * 2001):
        assert (await ana.post(chat, json={"text": text})).status_code == 422
    unknown = f"/conversations/{uuid4()}/messages"
    assert (await ana.post(unknown, json={"text": "Hi"})).status_code == 404
    assert (await ana.get(unknown)).status_code == 404
    assert (await ana.post(f"/owner-messages/{uuid4()}/done")).status_code == 409
    app.state.text_model = None
    assert (await ana.post(chat, json={"text": "Hi"})).status_code == 503
    assert receptionist.turns == []


async def test_a_run_has_no_private_details(write: Write, session_factory) -> None:
    await write("I am Sam Reed")
    async with session_factory() as session:
        [run] = (await session.scalars(select(AgentRun))).all()
    assert run.agent == "receptionist" and run.work_id.startswith("message-")
    values = [getattr(run, column.name) for column in AgentRun.__table__.columns]
    assert "Sam" not in str(values)


# --- The price check ----------------------------------------------------------


async def test_a_wrong_price_gets_one_second_chance(
    write: Write, ana: AsyncClient, rules: dict[str, Any], receptionist
) -> None:
    assert await publish(ana, await save(ana, set_call_out_fee(rules, "120.00"))) == 204
    receptionist.says = ["The fee is 100 dollars.", "The fee is 120 dollars."]
    assert await write("What is the call-out fee?") == "The fee is 120 dollars."
    assert await owner_messages(ana) == []


async def test_a_wrong_price_never_reaches_the_customer(
    write: Write, ana: AsyncClient, chat: str, receptionist
) -> None:
    receptionist.says = ["It is $100.", "It is $90."]
    assert await write("What is the call-out fee?") == SORRY
    assert "$" not in str((await ana.get(chat)).json())
    assert "call-out fee" in (await owner_messages(ana))[0]["text"]
    assert "bad_answer" in str((await ana.get("/exceptions")).json())
