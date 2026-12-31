"""Connecting a caller with a person, and what happens if nobody answers."""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4
from xml.etree import ElementTree

import pytest
from conftest import Login
from httpx2 import AsyncClient
from test_calls import NOTE, wait_until
from test_phone_line import (  # noqa: F401
    ADDRESS,
    CALL,
    NUMBER,
    SECRET,
    Twilio,
    receive_sound,
    twilio,
    wait_until_saved,
)
from twilio.http.http_client import TwilioHttpClient
from twilio.http.response import Response as TwilioResponse
from websockets.asyncio.client import ClientConnection

from backend.assistant.evals.receptionist import RULES
from backend.assistant.harness.runners import silence
from backend.business_setup import transfer_numbers
from backend.business_setup.contract import Action, AgentName, Rulebook
from backend.business_setup.opening_hours import is_open
from backend.business_setup.permissions import grant
from backend.business_setup.transfer_numbers import (
    TransferNumbers,
    choose_transfer_numbers,
)
from backend.business_setup.versions import publish, save_draft
from backend.channels.models import CallTransfer, OwnerMessage
from backend.channels.voice.transfer import CallTransferrer
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.control.models import ActionRecord, AgentRun
from backend.platform.identity.models import Role
from backend.platform.identity.users import find_user_by_email

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

OFFICE, URGENT = "+12505550101", "+12505550102"
PERSON = {"reason": "Sam asks about an invoice.", "is_urgent": False}
FLOOD = {"reason": "Water keeps running in the kitchen.", "is_urgent": True}


class Phone:
    """What our code asked Twilio to do, and how Twilio answers."""

    def __init__(self) -> None:
        self.steps: list[ElementTree.Element] = []
        self.status = 200


@pytest.fixture
def phone(monkeypatch: pytest.MonkeyPatch, twilio: Twilio) -> Iterator[Phone]:
    phone = Phone()

    def pretend(_client: object, method: str, url: str, **details: Any) -> Any:
        assert (method, url.rsplit("/", 1)[1]) == ("POST", "CA1.json")
        phone.steps.append(ElementTree.fromstring(details["data"]["Twiml"]))
        return TwilioResponse(phone.status, '{"message": "no", "code": 21220}')

    monkeypatch.setattr(TwilioHttpClient, "request", pretend)
    app = twilio.app
    transferrer = CallTransferrer(app.state.twilio, ADDRESS)
    monkeypatch.setitem(
        REGISTERED_ACTIONS, Action.TRANSFER_CALL, transferrer.create_action()
    )
    monkeypatch.setattr(transfer_numbers, "is_open", lambda _rules: True)
    yield phone


@pytest.fixture
async def allowed(login: Login, session_factory: Any) -> AsyncClient:
    """The owner published rules, chose the numbers, and gave the permission."""
    browser = await login("ana@example.com")
    async with session_factory() as session:
        user = await find_user_by_email(session, "ana@example.com")
        await publish(
            session, user, await save_draft(session, user, RULES, [], [], None)
        )
        await grant(session, user, Action.TRANSFER_CALL, AgentName.RECEPTIONIST)
        await choose_transfer_numbers(session, user, TransferNumbers(OFFICE, URGENT))
    return browser


async def ask_for_a_person(
    twilio: Twilio, line: ClientConnection, request: dict[str, Any] = PERSON
) -> None:
    twilio.server.says = ["Hi.", request, "Okay."]
    await twilio.start(line, await twilio.get_ticket())
    await receive_sound(line, 800)
    await twilio.server.hear("Can I talk with a person?")


@pytest.fixture
async def ringing(
    twilio: Twilio, phone: Phone, allowed: AsyncClient
) -> AsyncIterator[CallTransfer]:
    """The phone of the person rings now."""
    async with twilio.open_line() as line:
        await ask_for_a_person(twilio, line)
        await wait_until(lambda: bool(phone.steps))
        await line.send(json.dumps({"event": "stop"}))
    await wait_until_saved(twilio)
    [transfer] = await twilio.rows(CallTransfer)
    yield transfer


async def tell(twilio: Twilio, transfer_id: UUID, what: str, **form: str) -> Any:
    path = f"/calls/transfers/{transfer_id}/{what}"
    answer = await twilio.ask(CALL | form, path=path)
    assert answer.is_success, answer.text
    return ElementTree.fromstring(answer.text)


# --- Ringing the person -------------------------------------------------------


async def test_the_person_is_called(
    twilio: Twilio, phone: Phone, ringing: CallTransfer
) -> None:
    [dial] = phone.steps[0]
    here = f"{ADDRESS}/calls/transfers/{ringing.id}"
    assert (dial.tag, dial.attrib["action"]) == ("Dial", f"{here}/ended")
    [number] = dial
    assert (number.text, number.attrib["url"]) == (OFFICE, f"{here}/announce")
    # The gateway checked it, and knows which permission allowed it.
    [action] = await twilio.rows(ActionRecord)
    assert (action.status, action.id) == ("confirmed", ringing.id)
    assert action.grant_id is not None
    # The caller may hang up now, and the owner still knows about them.
    [message] = await twilio.rows(OwnerMessage)
    assert "invoice" in message.text and message.contact == NUMBER


async def test_the_person_hears_the_reason_and_must_press_1(
    twilio: Twilio, ringing: CallTransfer
) -> None:
    gather, hangup = await tell(twilio, ringing.id, "announce")
    assert "Sam asks about an invoice. Press 1" in gather.find("Say").text
    assert hangup.tag == "Hangup"  # an answering machine presses nothing


async def test_if_the_person_takes_the_call_nobody_has_to_call_back(
    twilio: Twilio, ringing: CallTransfer
) -> None:
    assert len(await tell(twilio, ringing.id, "accept", Digits="1")) == 0
    assert await twilio.rows(OwnerMessage) == []
    [end] = await tell(twilio, ringing.id, "ended")
    assert end.tag == "Hangup"


async def test_another_key_is_not_a_yes(twilio: Twilio, ringing: CallTransfer) -> None:
    [end] = await tell(twilio, ringing.id, "accept", Digits="5")
    assert end.tag == "Hangup"
    assert len(await twilio.rows(OwnerMessage)) == 1


async def test_nobody_answers_and_the_receptionist_comes_back(
    twilio: Twilio, ringing: CallTransfer
) -> None:
    connection = (await tell(twilio, ringing.id, "ended"))[0]
    ticket = connection.find("Stream/Parameter").attrib["value"]
    twilio.server.received.clear()
    twilio.server.says = ["Sorry, nobody could answer.", NOTE, "Okay."]
    async with twilio.open_line() as line:
        await twilio.start(line, ticket)
        await receive_sound(line, 800)
        await twilio.server.hear("Then on Tuesday.")
        await receive_sound(line, 800)
    async with asyncio.timeout(10):
        while [run.status for run in await twilio.rows(AgentRun)] != ["finished"] * 2:
            await asyncio.sleep(0.05)

    # Two pieces of work. With one ID, the second would look like a retry of the first.
    assert len({run.work_id for run in await twilio.rows(AgentRun)}) == 2

    instructions = twilio.server.received[0]["session"]["instructions"]
    assert "Caller: Can I talk with a person?" in instructions
    greeting = twilio.server.received[1]["item"]["content"][0]["text"]
    assert "nobody could take the call" in greeting and "Emma" not in greeting
    # It is still one call, with one message for the owner.
    [message] = await twilio.rows(OwnerMessage)
    assert message.text == NOTE["text"]


async def test_the_message_of_the_receptionist_stays(
    twilio: Twilio, phone: Phone, allowed: AsyncClient
) -> None:
    async with twilio.open_line() as line:
        twilio.server.says = ["Hi.", NOTE, "Noted.", PERSON, "Okay."]
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
        await twilio.server.hear("On Tuesday please.")
        await receive_sound(line, 800)
        await twilio.server.hear("And I want a person.")
        await wait_until(lambda: bool(phone.steps))
    await wait_until_saved(twilio)
    [transfer] = await twilio.rows(CallTransfer)
    await tell(twilio, transfer.id, "accept", Digits="1")
    [message] = await twilio.rows(OwnerMessage)
    assert message.text == NOTE["text"]


async def test_the_caller_first_hears_our_last_words(
    twilio: Twilio, phone: Phone, allowed: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited = []
    original = silence.Silence.wait_until_heard

    async def wait(self: silence.Silence) -> None:
        waited.append(len(phone.steps))
        await original(self)

    monkeypatch.setattr(silence.Silence, "wait_until_heard", wait)
    async with twilio.open_line() as line:
        await ask_for_a_person(twilio, line)
        await wait_until(lambda: bool(phone.steps))
    assert waited == [0]


async def test_waiting_until_the_caller_heard_us(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, slept = [100.0], []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(silence, "monotonic", lambda: now[0])
    monkeypatch.setattr(silence.asyncio, "sleep", sleep)
    quiet = silence.Silence()
    quiet.agent_speaks_until(102.0)
    await quiet.wait_until_heard()
    assert slept == [2.0, silence.SECONDS_ON_THE_WAY]


# --- When it is not possible --------------------------------------------------


async def answers_of_the_tool(twilio: Twilio, request: dict[str, Any]) -> str:
    async with twilio.open_line() as line:
        await ask_for_a_person(twilio, line, request)

        def outputs() -> list[str]:
            return [
                message["item"]["output"]
                for message in twilio.server.received
                if message["type"] == "conversation.item.create"
                and message["item"]["type"] == "function_call_output"
            ]

        await wait_until(lambda: bool(outputs()))
    await wait_until_saved(twilio)
    return outputs()[0]


async def test_outside_opening_hours_only_urgent_calls(
    twilio: Twilio,
    phone: Phone,
    allowed: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transfer_numbers, "is_open", lambda _rules: False)
    assert "only urgent calls" in await answers_of_the_tool(twilio, PERSON)
    assert phone.steps == []


async def test_an_urgent_call_at_night_goes_to_the_urgent_number(
    twilio: Twilio,
    phone: Phone,
    allowed: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transfer_numbers, "is_open", lambda _rules: False)
    async with twilio.open_line() as line:
        await ask_for_a_person(twilio, line, FLOOD)
        await wait_until(lambda: bool(phone.steps))
    await wait_until_saved(twilio)
    assert phone.steps[0].find("Dial/Number").text == URGENT
    [message] = await twilio.rows(OwnerMessage)
    assert message.is_urgent
    [transfer] = await twilio.rows(CallTransfer)
    gather, _hangup = await tell(twilio, transfer.id, "announce")
    assert "This is urgent." in gather.find("Say").text


async def test_if_twilio_says_no_nothing_happened(
    twilio: Twilio, phone: Phone, allowed: AsyncClient
) -> None:
    phone.status = 400
    assert "could not be transferred" in await answers_of_the_tool(twilio, PERSON)
    assert await twilio.rows(CallTransfer) == []
    assert await twilio.rows(OwnerMessage) == []
    [action] = await twilio.rows(ActionRecord)
    assert action.status == "failed"


async def tools_of_the_receptionist(twilio: Twilio) -> list[str]:
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
    await wait_until_saved(twilio)
    session = twilio.server.received[0]["session"]
    has_tool = "transfer_call" in [tool["name"] for tool in session["tools"]]
    assert has_tool == ("Reaching a person" in session["instructions"])
    return [tool["name"] for tool in session["tools"]]


async def test_with_permission_she_knows_the_tool(
    twilio: Twilio, phone: Phone, allowed: AsyncClient
) -> None:
    assert "transfer_call" in await tools_of_the_receptionist(twilio)
    # And she never sees the numbers.
    assert OFFICE not in json.dumps(twilio.server.received)


async def test_without_permission_she_only_takes_messages(
    twilio: Twilio, phone: Phone, allowed: AsyncClient
) -> None:
    permissions = (await allowed.get("/permissions/history")).json()
    for permission in permissions:
        gone = await allowed.delete(f"/permissions/{permission['id']}")
        assert gone.is_success, gone.text
    assert "transfer_call" not in await tools_of_the_receptionist(twilio)


async def test_without_numbers_she_only_takes_messages(
    twilio: Twilio, phone: Phone, allowed: AsyncClient
) -> None:
    assert (await allowed.put("/transfer-numbers", json={})).is_success
    assert "transfer_call" not in await tools_of_the_receptionist(twilio)


# --- If the receptionist or our server fails ----------------------------------


async def test_the_steps_for_twilio_if_we_fail(
    twilio: Twilio,
    phone: Phone,
    allowed: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps = ElementTree.fromstring((await twilio.ask(CALL)).text)
    assert [step.tag for step in steps] == ["Connect", "Say", "Say", "Dial", "Say"]
    assert steps.find("Dial").text == OFFICE
    monkeypatch.setattr(transfer_numbers, "is_open", lambda _rules: False)
    steps = ElementTree.fromstring((await twilio.ask(CALL)).text)
    assert steps.find("Dial") is None  # nobody is woken up


# --- Who may do what ----------------------------------------------------------


async def test_only_twilio_may_use_these_addresses(
    twilio: Twilio, ringing: CallTransfer
) -> None:
    for what in ("announce", "accept", "ended"):
        path = f"/calls/transfers/{ringing.id}/{what}"
        answer = await twilio.ask(CALL | {"Digits": "1"}, "wrong", path=path)
        assert answer.status_code == 403
    unknown = await twilio.ask(CALL, path=f"/calls/transfers/{uuid4()}/ended")
    assert unknown.status_code == 404
    assert len(await twilio.rows(OwnerMessage)) == 1


async def test_choosing_the_numbers(login: Login) -> None:
    owner = await login("ana@example.com")
    nobody = {"office": None, "urgent": None}
    assert (await owner.get("/transfer-numbers")).json() == nobody
    numbers = {"office": OFFICE, "urgent": URGENT}
    assert (await owner.put("/transfer-numbers", json=numbers)).json() == numbers
    assert (await owner.get("/transfer-numbers")).json() == numbers
    for wrong in ("250-555-0101", "+0123456789", "911", "+1250555010x"):
        answer = await owner.put("/transfer-numbers", json={"office": wrong})
        assert answer.status_code == 422
    technician = await login("tech@example.com", Role.TECHNICIAN)
    assert (await technician.get("/transfer-numbers")).status_code == 403


# --- Opening hours ------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2027-01-11T08:00-08:00", True),  # Monday, exactly at opening
        ("2027-01-11T07:59-08:00", False),
        ("2027-01-11T17:00-08:00", False),  # exactly at closing
        ("2027-01-11T23:00+00:00", True),  # 15:00 in Vancouver
        ("2027-01-10T12:00-08:00", False),  # Sunday
    ],
)
def test_opening_hours(moment: str, expected: bool) -> None:
    assert is_open(RULES, datetime.fromisoformat(moment)) is expected


def test_special_opening_hours() -> None:
    monday = datetime.fromisoformat("2027-01-11T23:30-08:00")
    all_day = RULES.model_dump(mode="json")
    [location] = all_day["locations"]
    location["hours"]["monday"] = [{"opens": "00:00", "closes": "00:00"}]
    assert is_open(Rulebook.model_validate(all_day), monday)
    location["closed_dates"] = ["2027-01-11"]
    assert not is_open(Rulebook.model_validate(all_day), monday)
    assert not is_open(Rulebook(), monday)  # we do not know, so nobody is called
