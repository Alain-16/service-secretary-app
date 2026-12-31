from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.contract import (
    ConversationMessage,
    OwnerNote,
    Reply,
    Turn,
    ask_receptionist,
    list_visits,
)
from backend.business_setup.contract import Rulebook, get_live_rules
from backend.channels.models import Conversation, Message, Sender
from backend.channels.owner_messages import find_open_message, read_note, save_note

SessionFactory = async_sessionmaker[AsyncSession]

MESSAGES_TO_READ = 40

SORRY = (
    "Sorry, I cannot answer this right now. I have passed your message on to our team."
)


async def start_conversation(session: AsyncSession) -> Conversation:
    conversation = Conversation()
    session.add(conversation)
    await session.commit()
    return conversation


async def list_messages(
    session: AsyncSession, conversation_id: UUID, limit: int | None = None
) -> list[Message]:
    """Return the messages, the oldest first. With a limit: only the last ones."""
    newest_first = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.id.desc())
        .limit(limit)
    )
    return list(reversed(newest_first.all()))


# --- Answering one message ----------------------------------------------------


async def answer_customer(
    session_factory: SessionFactory, model: Any, conversation_id: UUID, text: str
) -> str | None:
    """Save what the customer wrote, and return the reply.

    None means: the customer wrote again before this reply was ready. The answer to
    that newer message is also the answer to this one.
    """
    # Three short visits to the database. We do not keep a connection open while the
    # model thinks, because then a few slow answers could block the whole app.
    async with session_factory() as session:
        message_id = await save_customer_message(session, conversation_id, text)
    reply = await answer_message(session_factory, model, conversation_id, message_id)
    return reply.text if reply else None


async def answer_message(
    session_factory: SessionFactory,
    model: Any,
    conversation_id: UUID,
    message_id: int,
    phone_number: str | None = None,
    greeting: str = "",
) -> Message | None:
    """Answer a message that is saved already. The greeting comes before the reply."""
    async with session_factory() as session:
        turn, rules_version = await prepare_turn(session, conversation_id, phone_number)

    work_id = f"message-{message_id}"
    reply = await ask_receptionist(
        session_factory, model, turn, work_id, conversation_id, phone_number
    )
    if reply is None:
        # Read it again: perhaps a visit was booked before the agent failed.
        async with session_factory() as session:
            turn, _version = await prepare_turn(session, conversation_id, phone_number)
        reply = apologize(turn)
    reply.reply = greeting + reply.reply

    async with session_factory() as session:
        return await save_reply(
            session, conversation_id, message_id, reply, rules_version, phone_number
        )


async def save_customer_message(
    session: AsyncSession, conversation_id: UUID, text: str
) -> int:
    """Save it before the agent starts, so a crash cannot lose it (rule A3)."""
    await lock_conversation(session, conversation_id)
    message = Message(
        conversation_id=conversation_id, sender=Sender.CUSTOMER, text=text
    )
    session.add(message)
    await session.commit()
    return message.id


async def lock_conversation(session: AsyncSession, conversation_id: UUID) -> None:
    """Until the commit, nobody else can add a message to this conversation."""
    await session.get_one(Conversation, conversation_id, with_for_update=True)


async def prepare_turn(
    session: AsyncSession, conversation_id: UUID, phone_number: str | None = None
) -> tuple[Turn, int | None]:
    """Collect what the receptionist needs, and the version number of the rules."""
    # Read the rules again for every message, so a new price is used at once.
    live = await get_live_rules(session)
    rules = live.rulebook if live else Rulebook()
    earlier = await find_open_message(session, conversation_id)
    messages = await list_messages(session, conversation_id, MESSAGES_TO_READ)
    turn = Turn(
        rules=rules,
        local_time=write_local_time(rules),
        message_for_owner=read_note(earlier),
        has_phone_number=phone_number is not None,
        visits=await list_visits(session, conversation_id, rules.profile.timezone),
        conversation=[
            ConversationMessage(sender=message.sender.value, text=message.text)
            for message in messages
        ],
    )
    return turn, live.version if live else None


def write_local_time(rules: Rulebook) -> str | None:
    """For example "Sunday 10 January 2027, 14:00".

    With the name of the day, because models make mistakes when they calculate it.
    """
    timezone = rules.profile.timezone
    if timezone is None:
        return None
    return datetime.now(timezone).strftime("%A %d %B %Y, %H:%M")


def apologize(turn: Turn) -> Reply:
    """The agent failed, so our own code answers and gives the message to a person."""
    unanswered: list[str] = []
    for message in reversed(turn.conversation):
        if message.sender != "customer":
            break
        unanswered.insert(0, message.text)

    earlier = turn.message_for_owner
    lines = [earlier.text] if earlier else []
    lines += ["The receptionist could not answer this:", *unanswered]
    lines += [
        f"In this conversation: visit for {visit.service_id} on {visit.start}"
        f" ({visit.status}). The customer may not know about it."
        for visit in turn.visits
    ]
    note = OwnerNote(
        name=None,
        contact=None,
        text="\n".join(lines),
        # Nobody has read it yet, so it could be urgent.
        is_urgent=True,
    )
    return Reply(reply=SORRY, message_for_owner=note, unknown=[])


async def save_reply(
    session: AsyncSession,
    conversation_id: UUID,
    message_id: int,
    reply: Reply,
    rules_version: int | None,
    phone_number: str | None = None,
) -> Message | None:
    """Save the reply and the message for the owner in one commit: both or neither.

    So "I passed your message on" is always true.
    """
    await lock_conversation(session, conversation_id)
    newest = await session.scalar(
        select(func.max(Message.id)).where(
            Message.conversation_id == conversation_id,
            # Our own confirmation of a visit can come in between.
            Message.sender == Sender.CUSTOMER,
        )
    )
    if newest != message_id:
        return None  # the customer wrote again, and that message gets the answer

    message = Message(
        conversation_id=conversation_id,
        sender=Sender.RECEPTIONIST,
        text=reply.reply,
        rules_version=rules_version,
    )
    session.add(message)
    if reply.message_for_owner is not None:
        await save_note(session, conversation_id, reply.message_for_owner, phone_number)
    await session.commit()
    return message
