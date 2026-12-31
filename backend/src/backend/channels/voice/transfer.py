"""Connects a caller with a person.

1. The agent asks for it. The gateway checks if that is allowed, and calls "run" here.
2. Twilio rings the person, and the caller waits.
3. The person hears who is calling and why, and presses 1. An answering machine cannot do
   that, so a caller never ends there by accident.
4. If nobody presses 1, the caller goes back to the receptionist.
"""

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client
from twilio.twiml.voice_response import Dial, Gather, VoiceResponse

from backend.assistant.contract import OwnerNote
from backend.business_setup.contract import AgentName, get_transfer_numbers
from backend.channels.models import CallSession, CallTransfer, OwnerMessage
from backend.channels.owner_messages import find_open_message, save_note
from backend.control.contract import ActionContext, ActionDefinition
from backend.platform.errors import ConflictError

SECONDS_TO_RING = 20
SECONDS_TO_PRESS_1 = 10

NOBODY_NOW = "Nobody can take this call now. Outside opening hours, we connect only urgent calls."


class TransferDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=300)
    is_urgent: bool


class CallTransferrer:
    """The two functions that the gateway needs, and what they need themselves."""

    def __init__(self, twilio: Client, our_address: str) -> None:
        self.twilio = twilio
        self.our_address = our_address

    async def check(self, context: ActionContext) -> None:
        await self.find_number(context)

    async def run(self, context: ActionContext) -> str:
        session, conversation_id = context.session, context.target_id
        number = await self.find_number(context)
        call = await session.get_one(CallSession, conversation_id)
        transfer = CallTransfer(
            id=context.action_id,
            conversation_id=conversation_id,
            reason=context.input.reason,
            is_urgent=context.input.is_urgent,
        )
        session.add(transfer)
        # The caller may hang up while it rings. With this message, the owner still
        # knows about them. If the person takes the call, we remove it again.
        if await find_open_message(session, conversation_id) is None:
            note = OwnerNote(
                name=None,
                contact=None,
                text=describe(transfer.reason),
                is_urgent=transfer.is_urgent,
            )
            await save_note(session, conversation_id, note, call.caller_number)
        # If the database refuses something, we must know that before Twilio rings.
        await session.flush()

        steps = ring_person(self.our_address, transfer.id, number)
        try:
            # This ends the sound connection with the receptionist.
            await asyncio.to_thread(
                self.twilio.calls(call.twilio_id).update, twiml=steps
            )
        except TwilioRestException as error:
            # Twilio answered "no", so nothing happened. For example: they hung up.
            raise ConflictError("The call could not be transferred.") from error
        return str(transfer.id)

    async def find_number(self, context: ActionContext) -> str:
        numbers = await get_transfer_numbers(context.session)
        number = numbers.choose(context.rules.rulebook, context.input.is_urgent)
        if number is None:
            raise ConflictError(NOBODY_NOW)
        return number

    async def find_deadline(self, _context: ActionContext) -> datetime:
        """Nobody can approve this later, because the caller is on the line now."""
        return datetime.now(UTC)

    def create_action(self) -> ActionDefinition:
        return ActionDefinition(
            input_type=TransferDetails,
            agents=frozenset({AgentName.RECEPTIONIST}),
            roles=frozenset(),
            check=self.check,
            run=self.run,
            find_deadline=self.find_deadline,
        )


def describe(reason: str) -> str:
    return f"Wanted to talk with a person: {reason}"


# --- What Twilio must do ------------------------------------------------------


def ring_person(our_address: str, transfer_id: UUID, number: str) -> str:
    here = f"{our_address}/calls/transfers/{transfer_id}"
    steps = VoiceResponse()
    dial = Dial(action=f"{here}/ended", timeout=SECONDS_TO_RING)
    dial.number(number, url=f"{here}/announce")
    steps.append(dial)
    return str(steps)


def announce_caller(our_address: str, transfer: CallTransfer) -> str:
    """Only the person who picks up hears this."""
    here = f"{our_address}/calls/transfers/{transfer.id}"
    steps = VoiceResponse()
    question = Gather(num_digits=1, action=f"{here}/accept", timeout=SECONDS_TO_PRESS_1)
    reason = transfer.reason.rstrip(". ")
    urgent = "This is urgent. " if transfer.is_urgent else ""
    question.say(
        f"A customer is on the line. {urgent}{reason}. Press 1 to talk with them."
    )
    steps.append(question)
    steps.hangup()  # they pressed nothing
    return str(steps)


# --- What happened ------------------------------------------------------------


async def accept_transfer(session: AsyncSession, transfer: CallTransfer) -> None:
    """The person pressed 1, so nobody has to call back."""
    await session.execute(
        update(CallTransfer)
        .where(CallTransfer.id == transfer.id)
        .values(accepted_at=func.now())
    )
    reasons = await session.scalars(
        select(CallTransfer.reason).where(
            CallTransfer.conversation_id == transfer.conversation_id
        )
    )
    # Only our own message from "run". What the receptionist wrote down stays.
    await session.execute(
        delete(OwnerMessage).where(
            OwnerMessage.conversation_id == transfer.conversation_id,
            OwnerMessage.done_at.is_(None),
            OwnerMessage.text.in_([describe(reason) for reason in reasons]),
        )
    )
    await session.commit()
