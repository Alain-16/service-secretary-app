"""The addresses that Twilio uses for a phone call.

First Twilio asks: somebody is calling, what must I do? We answer: connect the sound to
our second address. Then the sound goes both ways until the caller hangs up. The other
addresses are for a caller who wants to talk with a person, see transfer.py.
"""

import asyncio
from dataclasses import dataclass
from secrets import token_urlsafe
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, ValidationError
from twilio.twiml.voice_response import Connect, VoiceResponse

from backend.business_setup.contract import (
    Rulebook,
    get_live_rules,
    get_transfer_numbers,
)
from backend.channels.calls import Caller, answer_call
from backend.channels.models import CallSession, CallTransfer
from backend.channels.twilio_requests import OurAddress, SignedForm, answer_twilio
from backend.channels.voice.transfer import (
    SECONDS_TO_RING,
    accept_transfer,
    announce_caller,
)
from backend.channels.voice.twilio_line import TwilioLine
from backend.platform.database import DatabaseSession
from backend.platform.logs import correlation_id

INCOMING_PATH = "/calls/incoming"
STREAM_PATH = "/calls/stream"

# How long Twilio has to connect the sound, and to say which call it is.
TICKET_WORKS_SECONDS = 60
SECONDS_TO_START = 10

SORRY = "Sorry, we have a technical problem."
CONNECTING = "One moment please, I will try to connect you with a person."
CALL_AGAIN = (
    "If you could not talk with anybody, please call again in a few minutes. If you are"
    " in danger, hang up and call the emergency services."
)

# If a caller hides their number, Twilio sends one of these. On the keys of a phone
# they spell: anonymous, restricted, blocked, unknown and unavailable.
HIDDEN_NUMBERS = {
    "+266696687",
    "+7378742833",
    "+2562533",
    "+8656696",
    "+86282452253",
}

router = APIRouter()


class ExpectedCalls:
    """The calls that Twilio told us about, and that are not connected yet.

    Everybody on the internet can open our second address, and there Twilio does not
    prove who it is. So our first address, where it does, gives it a secret ticket. A
    ticket works once, and only for a minute.
    """

    def __init__(self) -> None:
        self.calls: dict[str, tuple[Caller, float]] = {}

    def add(self, caller: Caller) -> str:
        now = monotonic()
        # Forget the callers who hung up before they were connected.
        self.calls = {
            ticket: call for ticket, call in self.calls.items() if call[1] > now
        }
        ticket = token_urlsafe(32)
        self.calls[ticket] = (caller, now + TICKET_WORKS_SECONDS)
        return ticket

    def take(self, ticket: str) -> Caller | None:
        caller, ends_at = self.calls.pop(ticket, (None, 0))
        return caller if ends_at > monotonic() else None


# --- What the addresses for a transfer need ------------------------------------


async def find_transfer(
    transfer_id: UUID, _form: SignedForm, session: DatabaseSession
) -> CallTransfer:
    transfer = await session.get(CallTransfer, transfer_id)
    if transfer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown transfer")
    return transfer


Transfer = Annotated[CallTransfer, Depends(find_transfer)]


# --- 1. Somebody is calling ---------------------------------------------------


@router.post(INCOMING_PATH)
async def welcome_call(
    request: Request,
    form: SignedForm,
    our_address: OurAddress,
    session: DatabaseSession,
) -> Response:
    caller = Caller(call_id=form["CallSid"], number=find_number(form.get("From", "")))
    ticket = request.app.state.expected_calls.add(caller)
    person = await find_person_now(session)
    return answer_twilio(write_instructions(our_address, ticket, person))


async def find_person_now(session: DatabaseSession) -> str | None:
    """Whom can we call if the receptionist fails? Only during opening hours."""
    live = await get_live_rules(session)
    numbers = await get_transfer_numbers(session)
    return numbers.choose(live.rulebook if live else Rulebook(), is_urgent=False)


def find_number(sender: str) -> str | None:
    """None if the caller hides their number."""
    is_number = sender.startswith("+") and sender not in HIDDEN_NUMBERS
    return sender if is_number else None


def write_instructions(our_address: str, ticket: str, person: str | None) -> str:
    """Tell Twilio what to do, in its own language: TwiML."""
    instructions = VoiceResponse()
    connect = Connect()
    # wss:// is https:// for a connection that stays open.
    stream = connect.stream(url=our_address.replace("https://", "wss://") + STREAM_PATH)
    stream.parameter(name="ticket", value=ticket)
    instructions.append(connect)
    # Twilio reads the rest only if we close the connection while the caller is still
    # there. If all is well, one of the two hangs up. So this means: something failed.
    # Twilio already has these steps, so they also work if our server just stopped.
    instructions.say(SORRY)
    if person is not None:
        instructions.say(CONNECTING)
        instructions.dial(person, timeout=SECONDS_TO_RING)
    instructions.say(CALL_AGAIN)
    return str(instructions)


# --- 2. The sound -------------------------------------------------------------


class StartDetails(BaseModel):
    customParameters: dict[str, str]


class StartMessage(BaseModel):
    event: Literal["start"]
    streamSid: str
    start: StartDetails


@dataclass(frozen=True)
class ConnectedCall:
    caller: Caller
    line: TwilioLine


@router.websocket(STREAM_PATH)
async def talk(socket: WebSocket) -> None:
    correlation_id.set(uuid4())  # so all logs of this call have the same ID
    await socket.accept()
    call = await connect_call(socket)
    if call is None:
        await socket.close(status.WS_1008_POLICY_VIOLATION)
        return
    state = socket.app.state
    # As soon as this function ends, also because of an error, the connection closes.
    await answer_call(state.session_factory, state.voice_model, call.line, call.caller)


async def connect_call(socket: WebSocket) -> ConnectedCall | None:
    """Return None if this is not a call that we expect."""
    try:
        async with asyncio.timeout(SECONDS_TO_START):
            await socket.receive_text()  # the first message only says "connected"
            message = StartMessage.model_validate_json(await socket.receive_text())
    except (TimeoutError, WebSocketDisconnect, ValidationError, KeyError):
        return None
    ticket = message.start.customParameters.get("ticket", "")
    caller = socket.app.state.expected_calls.take(ticket)
    if caller is None:
        return None
    call = socket.app.state.twilio.calls(caller.call_id)
    return ConnectedCall(caller, TwilioLine(socket, message.streamSid, call))


# --- 3. A person takes over ---------------------------------------------------


@router.post("/calls/transfers/{transfer_id}/announce")
async def announce(transfer: Transfer, our_address: OurAddress) -> Response:
    """The person picked up. Tell them who is calling, and let them press 1."""
    return answer_twilio(announce_caller(our_address, transfer))


@router.post("/calls/transfers/{transfer_id}/accept")
async def accept(
    transfer: Transfer, form: SignedForm, session: DatabaseSession
) -> Response:
    answer = VoiceResponse()
    if form.get("Digits") == "1":
        await accept_transfer(session, transfer)  # an empty answer connects them
    else:
        answer.hangup()
    return answer_twilio(str(answer))


@router.post("/calls/transfers/{transfer_id}/ended")
async def end_transfer(
    transfer: Transfer,
    request: Request,
    our_address: OurAddress,
    session: DatabaseSession,
) -> Response:
    """The call with the person is over, or nobody took it."""
    if transfer.accepted_at is not None:
        goodbye = VoiceResponse()
        goodbye.hangup()
        return answer_twilio(str(goodbye))
    # Back to the receptionist, in the same conversation.
    call = await session.get_one(CallSession, transfer.conversation_id)
    caller = Caller(call.twilio_id, call.caller_number, transfer.conversation_id)
    ticket = request.app.state.expected_calls.add(caller)
    # Nobody answered a moment ago, so we do not try the same person again.
    return answer_twilio(write_instructions(our_address, ticket, person=None))
