"""Confirms with a text message that a visit is booked, moved or cancelled.

Our code writes it, and not an AI."""

from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import AgentName, Rulebook
from backend.channels.messaging.sms import SmsSender, TextRefusedError
from backend.channels.messaging.threads import lock_number, start_thread
from backend.channels.models import CallSession, Message, Sender, TextThread
from backend.control.contract import (
    ActionContext,
    ActionDefinition,
    Booking,
    find_booking,
)
from backend.platform.errors import ConflictError
from backend.platform.phone_numbers import read_phone_number


class ConfirmationDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arrives_before: AwareDatetime | None = None  # None: the visit is cancelled


async def needs_confirmation(session: AsyncSession, visit_id: UUID) -> bool:
    booking = await find_booking(session, visit_id)
    if not booking.may_text:
        return False
    if booking.was_approved:
        return True  # the customer had to wait, and does not know it yet
    is_text_chat = await session.get(TextThread, booking.conversation_id) is not None
    was_a_call = await session.get(CallSession, booking.conversation_id) is not None
    # In a text chat, the receptionist just wrote that it is done. A call also becomes a
    # text chat, after our first confirmation. But the caller only heard it.
    return was_a_call or not is_text_chat


class VisitConfirmer:
    """The functions that the gateway needs.

    The target is the action that booked, moved or cancelled the visit.
    """

    def __init__(self, sender: SmsSender) -> None:
        self.sender = sender

    async def check(self, context: ActionContext) -> None:
        booking = await find_booking(context.session, context.target_id)
        if not booking.may_text:
            raise ConflictError("The customer did not agree to a text message")
        if read_phone_number(booking.phone) is None:
            raise ConflictError("We cannot send a text to this phone number")

    async def run(self, context: ActionContext) -> str:
        session = context.session
        booking = await find_booking(session, context.target_id)
        number = read_phone_number(booking.phone)
        text = write_confirmation(
            context.rules.rulebook, booking, context.input.arrives_before
        )
        # If they answer, the receptionist must know which visit it is about. So the
        # texts continue the conversation in which it was booked.
        await lock_number(session, number)
        if await session.get(TextThread, booking.conversation_id) is None:
            await start_thread(session, number, booking.conversation_id)
        message = Message(
            conversation_id=booking.conversation_id,
            sender=Sender.RECEPTIONIST,
            text=text,
        )
        session.add(message)
        # If the database refuses something, we must know that before we send it.
        await session.flush()
        try:
            message.twilio_id = await self.sender.send(number, text)
        except TextRefusedError as error:
            raise ConflictError("The text message was refused") from error
        return message.twilio_id

    async def find_deadline(self, context: ActionContext) -> datetime:
        """After the visit started, nobody needs a confirmation."""
        return (await find_booking(context.session, context.target_id)).start

    def create_action(self) -> ActionDefinition:
        return ActionDefinition(
            input_type=ConfirmationDetails,
            agents=frozenset({AgentName.RECEPTIONIST}),
            roles=frozenset(),
            check=self.check,
            run=self.run,
            find_deadline=self.find_deadline,
        )


def write_confirmation(
    rules: Rulebook, booking: Booking, arrives_before: datetime | None
) -> str:
    timezone = rules.profile.timezone
    start = booking.start.astimezone(timezone)
    names = {service.id: service.name for service in rules.services}
    company = f"{rules.profile.name}: your" if rules.profile.name else "Your"
    day = f"{start:%A} {start.day} {start:%B}"
    if arrives_before is None:
        return (
            f"{company} visit on {day} is cancelled.\n"
            "Was this not you? Reply to this text. Reply STOP to get no more texts."
        )
    done = "moved" if booking.was_moved else "booked"
    end = arrives_before.astimezone(timezone)
    return (
        f"{company} visit is {done}.\n"
        f"{names.get(booking.service_id, booking.service_id)}\n"
        f"{day}, we arrive between {start:%H:%M} and"
        f" {end:%H:%M}\n"
        f"{booking.address}\n"
        "Questions? Reply to this text. Reply STOP to get no more texts."
    )
