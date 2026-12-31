"""Saves a text message from a customer, and asks the worker to answer it."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.assistant.contract import OwnerNote, list_visits
from backend.channels.conversations import lock_conversation
from backend.channels.events import TextReceived
from backend.channels.messaging.threads import find_or_start_thread, lock_number
from backend.channels.models import Message, Sender
from backend.channels.owner_messages import save_note
from backend.platform.events.publishing import publish_event
from backend.platform.logs import correlation_id
from backend.platform.phone_numbers import read_phone_number

# If a text is only one of these words, Twilio stops all our texts to this customer and
# answers itself. We may not answer.
STOP_WORDS = {
    "STOP",
    "STOPALL",
    "UNSUBSCRIBE",
    "CANCEL",
    "END",
    "QUIT",
    "REVOKE",
    "OPTOUT",
}
# Twilio also answers these itself.
OTHER_WORDS = {"START", "UNSTOP", "HELP", "INFO"}

PICTURE = "(The customer sent a picture. You cannot see it.)"

# Two machines could answer each other forever, and every answer costs money.
TEXTS_PER_DAY = 50

ONLY_CANCEL = (
    'The customer wrote only "CANCEL" and has a visit. Perhaps they want to cancel it.'
    " We cannot text them any more, so please call them."
)
TOO_MANY = (
    f"This customer sent {TEXTS_PER_DAY} texts in one day, so the receptionist does not"
    " answer any more today. Please look at the conversation."
)


async def receive_text(
    session: AsyncSession, twilio_id: str, sender: str, text: str, has_picture: bool
) -> None:
    if not sender.startswith("+") or read_phone_number(sender) is None:
        return  # a company with a short number, such as a bank. Never answer those
    await lock_number(session, sender)
    if await session.scalar(select(Message.id).where(Message.twilio_id == twilio_id)):
        return  # Twilio sent it again, because our first answer got lost
    conversation_id = (await find_or_start_thread(session, sender)).conversation_id
    await lock_conversation(session, conversation_id)
    lines = [text.strip(), PICTURE if has_picture else ""]
    message = Message(
        conversation_id=conversation_id,
        sender=Sender.CUSTOMER,
        text="\n".join(filter(None, lines)) or "(empty)",
        twilio_id=twilio_id,
    )
    session.add(message)
    await session.flush()
    if await should_answer(session, conversation_id, sender, text):
        # Everything that this text causes gets the ID of the conversation. So we can
        # add up what it cost.
        correlation_id.set(conversation_id)
        publish_event(
            session,
            TextReceived(),
            source="channels",
            subject_id=conversation_id,
            source_version=message.id,
        )
    await session.commit()


async def should_answer(
    session: AsyncSession, conversation_id: UUID, number: str, text: str
) -> bool:
    word = text.strip(" .!\n").upper()
    if word == "CANCEL" and await list_visits(session, conversation_id, None):
        await tell_owner(session, conversation_id, number, ONLY_CANCEL)
    if word in STOP_WORDS | OTHER_WORDS:
        return False
    today = await session.scalar(
        select(func.count(Message.id)).where(
            Message.conversation_id == conversation_id,
            Message.sender == Sender.CUSTOMER,
            Message.created_at > datetime.now(UTC) - timedelta(days=1),
        )
    )
    if today == TEXTS_PER_DAY + 1:
        await tell_owner(session, conversation_id, number, TOO_MANY)
    return today <= TEXTS_PER_DAY


async def tell_owner(
    session: AsyncSession, conversation_id: UUID, number: str, text: str
) -> None:
    note = OwnerNote(name=None, contact=None, text=text, is_urgent=True)
    await save_note(session, conversation_id, note, number)
