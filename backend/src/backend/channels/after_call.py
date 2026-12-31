"""What happens after a phone call: a summary, and a message if somebody must call back."""

from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.contract import (
    ConversationMessage,
    EndedCall,
    OwnerNote,
    list_visits,
    write_call_summary,
)
from backend.business_setup.contract import get_live_rules
from backend.channels.conversations import list_messages
from backend.channels.events import CallEnded
from backend.channels.models import CallSession, CallTransfer, Sender
from backend.channels.owner_messages import find_open_message, read_note, save_note
from backend.platform.events.publishing import publish_event

SessionFactory = async_sessionmaker[AsyncSession]

SAID_NOTHING = "The caller said nothing."
NO_SUMMARY = "We could not write a summary of this call. Please read what was said."


# --- In the voice process: the call is over -----------------------------------


async def end_call(session: AsyncSession, conversation_id: UUID) -> None:
    """The receptionist is ready with this call. Save that, and tell the worker."""
    call = await session.get_one(CallSession, conversation_id)
    messages = await list_messages(session, conversation_id)
    # The last line is saved at the moment that they hang up. After a crash, this is
    # the last thing that we know.
    call.ended_at = messages[-1].created_at if messages else call.started_at
    if all(message.sender is Sender.RECEPTIONIST for message in messages):
        call.summary = SAID_NOTHING  # we do not need an AI for that
    else:
        publish_event(
            session,
            CallEnded(),
            source="channels",
            subject_id=conversation_id,
            source_version=len(messages),
        )
    # One commit for both: a call cannot end without a summary being asked for.
    await session.commit()


async def end_lost_calls(session: AsyncSession) -> None:
    """End the calls that were busy when the voice process crashed.

    Only for the start of the voice process, because then nobody can be on the line.
    """
    lost = await session.scalars(
        select(CallSession.conversation_id).where(CallSession.ended_at.is_(None))
    )
    for conversation_id in lost.all():
        await end_call(session, conversation_id)


# --- In the worker: write the summary -----------------------------------------


async def summarize_call(
    session_factory: SessionFactory,
    model: Any,
    conversation_id: UUID,
    work_id: str,
    is_last_try: bool,
) -> bool:
    """Return False if it did not work, and we should try it again later."""
    async with session_factory() as session:
        call = await read_call(session, conversation_id)
    # No open connection to the database while the model thinks.
    result = await write_call_summary(session_factory, model, call, work_id)
    if result is not None:
        summary, note = result.summary, result.follow_up
    elif is_last_try:
        summary, note = NO_SUMMARY, None
        if call.message_for_owner is None:
            # Nobody has read this call, so it could be urgent.
            note = OwnerNote(name=None, contact=None, text=NO_SUMMARY, is_urgent=True)
    else:
        return False
    async with session_factory() as session:
        await save_summary(session, conversation_id, summary, note)
    return True


async def read_call(
    session: AsyncSession,
    conversation_id: UUID,
    channel: Literal["phone", "text"] = "phone",
) -> EndedCall:
    messages = await list_messages(session, conversation_id)
    live = await get_live_rules(session)
    timezone = live.rulebook.profile.timezone if live else None
    return EndedCall(
        channel=channel,
        message_for_owner=read_note(await find_open_message(session, conversation_id)),
        visits=await list_visits(session, conversation_id, timezone),
        conversation=[
            ConversationMessage(sender=message.sender.value, text=message.text)
            for message in messages
        ],
    )


async def save_summary(
    session: AsyncSession, conversation_id: UUID, summary: str, note: OwnerNote | None
) -> None:
    call = await session.get_one(CallSession, conversation_id)
    call.summary = summary
    if note is not None:
        await save_follow_up(session, conversation_id, note, call.caller_number)
    await session.commit()


async def save_follow_up(
    session: AsyncSession, conversation_id: UUID, note: OwnerNote, number: str | None
) -> None:
    """Tell the owner what is unfinished. The caller of this function commits."""
    # If we tried to connect them with a person, the owner already has a message. Or
    # the person took the call, and then nobody has to call back. See voice/transfer.py.
    if await was_transferred(session, conversation_id):
        return
    earlier = await find_open_message(session, conversation_id)
    if earlier is not None and earlier.is_urgent:
        # The agent may make a message urgent, but never the other way round.
        note = note.model_copy(update={"is_urgent": True})
    await save_note(session, conversation_id, note, number)


async def was_transferred(session: AsyncSession, conversation_id: UUID) -> bool:
    transfer = await session.scalar(
        select(CallTransfer.id)
        .where(CallTransfer.conversation_id == conversation_id)
        .limit(1)
    )
    return transfer is not None
