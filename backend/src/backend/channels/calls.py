"""Answers one phone call, and saves what was said as a conversation."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.contract import (
    OwnerNote,
    PhoneCall,
    PhoneLine,
    SpokenLine,
    list_visits,
    talk_to_caller,
)
from backend.business_setup.contract import (
    Action,
    AgentName,
    PermissionLevel,
    Rulebook,
    TransferNumbers,
    find_permission,
    get_character,
    get_live_rules,
    get_transfer_numbers,
)
from backend.channels.after_call import end_call
from backend.channels.conversations import (
    list_messages,
    start_conversation,
    write_local_time,
)
from backend.channels.models import CallSession, Message, Sender
from backend.channels.owner_messages import find_open_message, save_note
from backend.platform.logs import correlation_id

SessionFactory = async_sessionmaker[AsyncSession]

CALLS_TO_SHOW = 50

CALL_FAILED = "A phone call stopped because of a technical problem. Please call the customer back."


@dataclass(frozen=True)
class Caller:
    call_id: str  # Twilio's ID of this call
    number: str | None  # None if they hide it
    # Only if they come back, because nobody took the transferred call.
    conversation_id: UUID | None = None


async def answer_call(
    session_factory: SessionFactory,
    model: Any,
    line: PhoneLine,
    caller: Caller | None = None,
) -> UUID:
    """Let the receptionist talk until the caller hangs up.

    It returns the ID of the conversation, where you can read what was said. We never
    save the sound. There is no caller if you talk through a microphone.
    """
    number = caller.number if caller else None
    async with session_factory() as session:
        live = await get_live_rules(session)
        character = await get_character(session)
        conversation_id = await find_or_start_conversation(session, caller)
        can_transfer = caller is not None and await may_transfer(session)
        earlier = await list_messages(session, conversation_id)
        rules = live.rulebook if live else Rulebook()
        visits = await list_visits(session, conversation_id, rules.profile.timezone)
    # Everything that this call causes gets its ID. So we can add up what it cost.
    correlation_id.set(conversation_id)
    rules_version = live.version if live else None

    # These two functions are inside this one, so they know which call it is. Each
    # needs the database for a moment only, and never during the whole call.
    async def write_line(spoken: SpokenLine) -> None:
        async with session_factory() as session:
            session.add(
                Message(
                    conversation_id=conversation_id,
                    sender=Sender.RECEPTIONIST if spoken.by_agent else Sender.CUSTOMER,
                    text=spoken.text,
                    rules_version=rules_version if spoken.by_agent else None,
                )
            )
            await session.commit()

    async def write_note(note: OwnerNote) -> None:
        async with session_factory() as session:
            await save_note(session, conversation_id, note, number)
            await session.commit()

    call = PhoneCall(
        line=line,
        rules=rules,
        local_time=write_local_time(rules),
        character=character,
        save_line=write_line,
        save_note=write_note,
        conversation_id=conversation_id,
        phone_number=number,
        visits=visits,
        transfer_id=conversation_id if can_transfer else None,
        said_before=[
            SpokenLine(message.sender is Sender.RECEPTIONIST, message.text)
            for message in earlier
        ],
    )
    work_id = f"call-{conversation_id}"
    if earlier:
        # They came back after a transfer. That is new work, and not a second attempt.
        work_id += f"-{len(earlier)}"
    went_well = await talk_to_caller(session_factory, model, call, work_id)
    if not went_well:
        await report_failure(session_factory, conversation_id, number)
    if caller is not None:
        async with session_factory() as session:
            await end_call(session, conversation_id)
    return conversation_id


async def find_or_start_conversation(
    session: AsyncSession, caller: Caller | None
) -> UUID:
    if caller is not None and caller.conversation_id is not None:
        call = await session.get_one(CallSession, caller.conversation_id)
        call.ended_at = None  # it goes on
        await session.commit()
        return caller.conversation_id
    conversation_id = (await start_conversation(session)).id
    if caller is not None:
        session.add(
            CallSession(
                conversation_id=conversation_id,
                twilio_id=caller.call_id,
                caller_number=caller.number,
            )
        )
        await session.commit()
    return conversation_id


async def may_transfer(session: AsyncSession) -> bool:
    """Is it useful to tell the receptionist about it? The gateway checks it again."""
    permission = await find_permission(
        session, Action.TRANSFER_CALL, AgentName.RECEPTIONIST
    )
    if permission.level is not PermissionLevel.GRANTED:
        return False
    return await get_transfer_numbers(session) != TransferNumbers()


async def report_failure(
    session_factory: SessionFactory, conversation_id: UUID, number: str | None
) -> None:
    """The caller got no good end, so a person has to call back."""
    async with session_factory() as session:
        earlier = await find_open_message(session, conversation_id)
        text = f"{earlier.text}\n{CALL_FAILED}" if earlier else CALL_FAILED
        note = OwnerNote(name=None, contact=None, text=text, is_urgent=True)
        await save_note(session, conversation_id, note, number)
        await session.commit()


async def list_calls(session: AsyncSession) -> list[CallSession]:
    """Return the last calls, the newest first."""
    return list(
        await session.scalars(
            select(CallSession)
            .order_by(CallSession.started_at.desc())
            .limit(CALLS_TO_SHOW)
        )
    )
