"""Twilio: who may connect a call, and the sound in both directions."""

import asyncio
import json
from base64 import b64decode, b64encode
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import numpy as np
import pytest
import uvicorn
from conftest import Login
from fastapi import FastAPI, WebSocketDisconnect
from httpx2 import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnected
from test_calls import NOTE, wait_until
from test_conversation import quick  # noqa: F401
from twilio.http.http_client import TwilioHttpClient
from twilio.http.response import Response as TwilioResponse
from twilio.request_validator import RequestValidator
from voice_server import VoiceServer
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from backend.business_setup.contract import Action
from backend.channels.models import CallSession, OwnerMessage
from backend.channels.voice import router as phone_router
from backend.channels.voice.phone_sound import FromPhone, ToPhone, squeeze, unsqueeze
from backend.channels.voice.router import ExpectedCalls, find_number
from backend.channels.voice.twilio_line import TwilioLine, create_twilio_client
from backend.control.models import AgentRun
from backend.entrypoints import voice as voice_process
from backend.platform.identity.models import Role
from backend.platform.settings import Settings

# ruff: noqa: F811

pytestmark = pytest.mark.anyio

SECRET = "the-secret-of-twilio"
ADDRESS = "https://phone.test"
NUMBER = "+12505550177"
CALL = {"CallSid": "CA1", "From": NUMBER, "To": "+12505550100"}


class Twilio:
    """Does what Twilio does when somebody calls."""

    def __init__(
        self,
        app: FastAPI,
        browser: AsyncClient,
        port: int,
        server: VoiceServer,
        factory: Any,
    ) -> None:
        self.app = app
        self.browser = browser
        self.port = port
        self.server = server
        self.session_factory = factory

    async def ask(
        self,
        form: dict[str, str],
        signature: str | None = None,
        path: str = "/calls/incoming",
    ) -> Response:
        if signature is None:
            validator = RequestValidator(SECRET)
            signature = validator.compute_signature(ADDRESS + path, form)
        return await self.browser.post(
            path, data=form, headers={"X-Twilio-Signature": signature}
        )

    async def get_ticket(self, form: dict[str, str] = CALL) -> str:
        answer = ElementTree.fromstring((await self.ask(form)).text)
        return answer.find("Connect/Stream/Parameter").attrib["value"]

    def open_line(self) -> connect:
        return connect(f"ws://127.0.0.1:{self.port}/calls/stream")

    async def start(self, line: ClientConnection, ticket: str) -> None:
        await line.send(json.dumps({"event": "connected", "protocol": "Call"}))
        details = {
            "accountSid": "AC1",
            "callSid": "CA1",
            "customParameters": {"ticket": ticket},
        }
        await line.send(
            json.dumps({"event": "start", "streamSid": "MZ1", "start": details})
        )

    async def rows(self, table: Any) -> list[Any]:
        async with self.session_factory() as session:
            return list(await session.scalars(select(table)))


@pytest.fixture
async def twilio(session_factory: Any) -> AsyncIterator[Twilio]:
    openai = VoiceServer()
    app = FastAPI(max_body_size=voice_process.app.max_body_size)
    app.include_router(phone_router.router)
    app.state.settings = SimpleNamespace(
        voice_url=ADDRESS + "/", twilio_auth_token=SecretStr(SECRET)
    )
    app.state.session_factory = session_factory
    app.state.voice_model = await openai.start()
    app.state.expected_calls = ExpectedCalls()
    app.state.twilio = create_twilio_client(
        SimpleNamespace(twilio_account_sid="AC1", twilio_auth_token=SecretStr(SECRET))
    )
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_config=None))
    running = asyncio.create_task(server.serve())
    await wait_until(lambda: server.started)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as browser:
        yield Twilio(app, browser, port, openai, session_factory)
    server.should_exit = True
    await running
    await openai.stop()


async def receive_sound(line: ClientConnection, size: int) -> bytes:
    sound = b""
    async with asyncio.timeout(5):
        while len(sound) < size:
            message = json.loads(await line.recv())
            assert message["streamSid"] == "MZ1"
            if message["event"] == "clear":
                continue
            assert message["event"] == "media"
            sound += b64decode(message["media"]["payload"])
    return sound


async def wait_until_saved(twilio: Twilio) -> AgentRun:
    async with asyncio.timeout(10):
        while True:
            runs = await twilio.rows(AgentRun)
            if runs and runs[0].status != "running":
                return runs[0]
            await asyncio.sleep(0.05)


# --- A normal call ------------------------------------------------------------


async def test_a_whole_call(twilio: Twilio, login: Login) -> None:
    twilio.server.says = ["Hi, this is Emma.", "We are open."]
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)  # a tenth of a second, 1 byte per number
        quiet = b64encode(b"\xff" * 160).decode()
        await line.send(json.dumps({"event": "media", "media": {"payload": quiet}}))
        await twilio.server.hear("Are you open?")
        await receive_sound(line, 800)
        await line.send(json.dumps({"event": "stop"}))
        with pytest.raises(ConnectionClosed):
            async with asyncio.timeout(10):
                while True:
                    await line.recv()
    run = await wait_until_saved(twilio)
    assert (run.status, run.failure) == ("finished", None)
    assert await twilio.rows(OwnerMessage) == []

    # The owner can find the call, and read it.
    owner = await login("owner@example.com")
    [call] = (await owner.get("/calls")).json()
    assert call["caller_number"] == NUMBER
    messages = await owner.get(f"/conversations/{call['conversation_id']}/messages")
    assert [message["text"] for message in messages.json()] == [
        "Hi, this is Emma.",
        "Are you open?",
        "We are open.",
    ]


async def test_the_sound_of_the_caller_reaches_openai(
    twilio: Twilio, monkeypatch: pytest.MonkeyPatch
) -> None:
    heard = bytearray()
    original = FromPhone.convert

    def convert(self: FromPhone, sound: bytes) -> bytes:
        heard.extend(sound)
        return original(self, sound)

    monkeypatch.setattr(FromPhone, "convert", convert)
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
        payload = b64encode(b"\x10" * 160).decode()
        for _ in range(3):
            await line.send(
                json.dumps({"event": "media", "media": {"payload": payload}})
            )
        await line.send(json.dumps({"event": "mark", "mark": {"name": "x"}}))
        await wait_until(lambda: len(heard) == 480)
    assert (await wait_until_saved(twilio)).failure is None


async def test_a_broken_connection_is_the_same_as_hanging_up(twilio: Twilio) -> None:
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
        line.transport.abort()
    assert (await wait_until_saved(twilio)).failure is None
    assert await twilio.rows(OwnerMessage) == []


@pytest.mark.parametrize("error", [WebSocketDisconnect(1006), WebSocketDisconnected()])
async def test_speaking_after_they_hung_up_is_no_mistake(error: Exception) -> None:
    class ClosedSocket:
        async def send_json(self, _message: object) -> None:
            raise error

    line = TwilioLine(ClosedSocket(), "MZ1", None)
    await line.play(bytes(4800))
    await line.stop_playing()


async def test_an_interruption_reaches_the_phone(twilio: Twilio) -> None:
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
        await twilio.server.hear("Wait!")
        async with asyncio.timeout(5):
            # A last bit of the greeting can still be on its way.
            while (message := json.loads(await line.recv()))["event"] == "media":
                pass
        assert message == {"event": "clear", "streamSid": "MZ1"}
    await wait_until_saved(twilio)


async def test_we_can_hang_up(
    twilio: Twilio, monkeypatch: pytest.MonkeyPatch, quick: None
) -> None:
    asked = []

    def pretend(_client: object, method: str, url: str, **details: Any) -> Any:
        asked.append((method, url, details["data"], details["auth"]))
        return TwilioResponse(200, "{}")

    monkeypatch.setattr(TwilioHttpClient, "request", pretend)
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await wait_until(lambda: bool(asked))
        await line.send(json.dumps({"event": "stop"}))
    [(method, url, data, auth)] = asked
    assert (method, data["Status"], auth) == ("POST", "completed", ("AC1", SECRET))
    assert url.endswith("/Accounts/AC1/Calls/CA1.json")
    assert (await wait_until_saved(twilio)).failure is None


# --- When it fails ------------------------------------------------------------


async def test_if_the_receptionist_fails_twilio_says_sorry(twilio: Twilio) -> None:
    ticket = await twilio.get_ticket()
    await twilio.server.stop()  # OpenAI is down
    async with twilio.open_line() as line:
        await twilio.start(line, ticket)
        # We close the line, and then Twilio reads the rest of the instructions.
        async with asyncio.timeout(20):
            await line.wait_closed()
    assert (await wait_until_saved(twilio)).status == "failed"
    [message] = await twilio.rows(OwnerMessage)
    assert message.is_urgent and "call the customer back" in message.text
    assert message.contact == NUMBER


async def test_the_instructions_for_twilio(twilio: Twilio) -> None:
    answer = await twilio.ask(CALL)
    assert answer.headers["content-type"].startswith("application/xml")
    connection, sorry, again = ElementTree.fromstring(answer.text)
    assert connection.find("Stream").attrib["url"] == "wss://phone.test/calls/stream"
    assert (connection.tag, sorry.tag) == ("Connect", "Say")
    assert "emergency services" in again.text


# --- The number of the caller -------------------------------------------------


@pytest.mark.parametrize(
    ("contact", "expected"), [(None, NUMBER), ("sam@example.com", "sam@example.com")]
)
async def test_the_owner_always_gets_a_number(
    twilio: Twilio, contact: str | None, expected: str
) -> None:
    twilio.server.says = ["Hi.", {**NOTE, "contact": contact}, "I passed it on."]
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        await receive_sound(line, 800)
        await twilio.server.hear("Please call me back.")
        await receive_sound(line, 800)
    await wait_until_saved(twilio)
    [message] = await twilio.rows(OwnerMessage)
    assert message.contact == expected


def test_a_hidden_number_is_not_a_number() -> None:
    assert find_number(NUMBER) == NUMBER
    for hidden in ("+266696687", "anonymous", ""):
        assert find_number(hidden) is None


# --- Who may connect a call ---------------------------------------------------


async def test_only_twilio_may_announce_a_call(twilio: Twilio) -> None:
    good = RequestValidator(SECRET).compute_signature(f"{ADDRESS}/calls/incoming", CALL)
    assert (await twilio.ask(CALL, good)).status_code == 200
    for signature in ("", "wrong"):
        assert (await twilio.ask(CALL, signature)).status_code == 403
    changed = CALL | {"From": "+12505550000"}
    assert (await twilio.ask(changed, good)).status_code == 403


async def test_a_very_large_request_is_refused(twilio: Twilio) -> None:
    assert (await twilio.ask({"CallSid": "x" * 200_000}, "")).status_code == 413


async def is_refused(line: ClientConnection) -> bool:
    async with asyncio.timeout(5):
        await line.wait_closed()
    return line.close_code == 1008


async def test_without_a_ticket_nobody_gets_the_receptionist(twilio: Twilio) -> None:
    async with twilio.open_line() as line:
        await twilio.start(line, "wrong")
        assert await is_refused(line)
    assert await twilio.rows(CallSession) == []
    assert twilio.server.calls == 0


async def test_a_ticket_works_only_once(twilio: Twilio) -> None:
    ticket = await twilio.get_ticket()
    async with twilio.open_line() as line:
        await twilio.start(line, ticket)
        await receive_sound(line, 800)
        async with twilio.open_line() as second:
            await twilio.start(second, ticket)
            assert await is_refused(second)
    await wait_until_saved(twilio)
    assert len(await twilio.rows(CallSession)) == 1


async def test_an_old_ticket_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1000.0
    monkeypatch.setattr(phone_router, "monotonic", lambda: now)
    calls = ExpectedCalls()
    caller = phone_router.Caller("CA1", NUMBER)
    old, other = calls.add(caller), calls.add(caller)
    assert calls.take(old) == caller
    now += 61
    assert calls.take(other) is None
    calls.add(caller)
    calls.add(caller)
    now += 61
    calls.add(caller)
    assert len(calls.calls) == 1  # the old ones are forgotten


@pytest.mark.parametrize("message", ["not json", "{}", '{"event":"media"}', b"bytes"])
async def test_strange_messages_are_refused(
    twilio: Twilio, message: str | bytes
) -> None:
    async with twilio.open_line() as line:
        await line.send("{}")
        await line.send(message)
        assert await is_refused(line)


async def test_somebody_who_says_nothing_is_refused(
    twilio: Twilio, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(phone_router, "SECONDS_TO_START", 0.1)
    async with twilio.open_line() as line:
        assert await is_refused(line)


async def test_a_technician_cannot_see_the_calls(login: Login) -> None:
    person = await login("tech@example.com", Role.TECHNICIAN)
    assert (await person.get("/calls")).status_code == 403


# --- The voice process --------------------------------------------------------


async def test_the_process_starts_only_with_its_settings(
    monkeypatch: pytest.MonkeyPatch, session_factory: object
) -> None:
    def use(**values: object) -> None:
        settings = Settings().model_copy(
            update={
                "openai_api_key": SecretStr("pretend"),
                "google_calendar_key": None,
                **values,
            }
        )
        monkeypatch.setattr(voice_process, "Settings", lambda: settings)

    monkeypatch.setattr(voice_process, "REGISTERED_ACTIONS", {})
    use(voice_url=None, twilio_auth_token=SecretStr("x"), twilio_account_sid="AC1")
    with pytest.raises(RuntimeError, match="VOICE_URL"):
        async with voice_process.lifespan(voice_process.app):
            pass
    use(voice_url=ADDRESS, twilio_auth_token=SecretStr("x"), twilio_account_sid=None)
    with pytest.raises(RuntimeError, match="TWILIO_ACCOUNT_SID"):
        async with voice_process.lifespan(voice_process.app):
            pass
    use(voice_url=ADDRESS, twilio_auth_token=SecretStr("x"), twilio_account_sid="AC1")
    async with voice_process.lifespan(voice_process.app):
        assert voice_process.app.state.expected_calls.calls == {}
        assert Action.TRANSFER_CALL in voice_process.REGISTERED_ACTIONS


# --- The sound itself ---------------------------------------------------------


def make_tone(per_second: int, numbers_per_second: int) -> np.ndarray:
    moments = np.arange(numbers_per_second) / numbers_per_second
    return (8000 * np.sin(2 * np.pi * per_second * moments)).astype("<i2")


def loudness(sound: np.ndarray) -> float:
    return float(np.sqrt(np.mean(sound[1000:].astype(float) ** 2)))


def test_our_mu_law_is_the_one_of_the_standard() -> None:
    # Known pairs from G.711.
    numbers = np.array([0, 32767, -32768, 1000, -1000], "<i2")
    assert list(squeeze(numbers)) == [0xFF, 0x80, 0x00, 0xCE, 0x4E]
    codes = np.arange(256)
    again = squeeze(unsqueeze(codes).astype("<i2"))
    assert all(again[codes != 127] == codes[codes != 127])  # 127 is a second zero


def test_a_voice_stays_the_same_and_high_tones_disappear() -> None:
    normal, high = make_tone(1000, 24000), make_tone(5500, 24000)

    def to_phone(tone: np.ndarray) -> np.ndarray:
        return unsqueeze(np.frombuffer(ToPhone().convert(tone.tobytes()), np.uint8))

    assert loudness(to_phone(normal)) == pytest.approx(loudness(normal), rel=0.02)
    assert loudness(to_phone(high)) < 0.02 * loudness(high)

    slow = make_tone(1000, 8000)
    heard = FromPhone().convert(squeeze(slow).tobytes())
    assert len(heard) == 48_000
    assert loudness(np.frombuffer(heard, "<i2")) == pytest.approx(
        loudness(slow), rel=0.02
    )


def test_you_cannot_hear_where_the_pieces_meet() -> None:
    tone = make_tone(1000, 24000).tobytes()
    whole = ToPhone().convert(tone)
    phone = ToPhone()
    # Pieces of a strange size, and even half a number.
    pieces = [phone.convert(tone[at : at + 1001]) for at in range(0, len(tone), 1001)]
    assert b"".join(pieces) == whole

    line = FromPhone()
    parts = [line.convert(whole[at : at + 160]) for at in range(0, len(whole), 160)]
    assert b"".join(parts) == FromPhone().convert(whole)


async def test_an_unexpected_error_also_closes_the_line(
    twilio: Twilio, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_details: object) -> None:
        raise OSError("the database is down")

    monkeypatch.setattr(phone_router, "answer_call", fail)
    async with twilio.open_line() as line:
        await twilio.start(line, await twilio.get_ticket())
        async with asyncio.timeout(5):
            await line.wait_closed()
