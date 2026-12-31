from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.assistant.contract import OwnerNote
from backend.channels.models import OwnerMessage
from backend.platform.errors import ConflictError
from backend.platform.identity.models import User


async def find_open_message(
    session: AsyncSession, conversation_id: UUID
) -> OwnerMessage | None:
    """Return what the receptionist passed on earlier, if nobody handled it yet."""
    return await session.scalar(
        select(OwnerMessage)
        .where(
            OwnerMessage.conversation_id == conversation_id,
            OwnerMessage.done_at.is_(None),
        )
        # If somebody is marking it as done at this moment, wait for that.
        .with_for_update()
    )


def read_note(message: OwnerMessage | None) -> OwnerNote | None:
    """Turn a row of the database into what an agent receives."""
    if message is None:
        return None
    return OwnerNote(
        name=message.name,
        contact=message.contact,
        text=message.text,
        is_urgent=message.is_urgent,
    )


async def save_note(
    session: AsyncSession,
    conversation_id: UUID,
    note: OwnerNote,
    caller_number: str | None = None,
) -> None:
    """Without a contact in the note, we use the number that the customer calls from."""
    message = await find_open_message(session, conversation_id)
    if message is None:
        message = OwnerMessage(conversation_id=conversation_id)
        session.add(message)
    message.text = note.text
    message.is_urgent = note.is_urgent
    message.name = note.name or message.name
    message.contact = note.contact or message.contact or caller_number


async def list_open_messages(session: AsyncSession) -> list[OwnerMessage]:
    return list(
        await session.scalars(
            select(OwnerMessage)
            .where(OwnerMessage.done_at.is_(None))
            .order_by(OwnerMessage.is_urgent.desc(), OwnerMessage.created_at)
        )
    )


async def mark_done(session: AsyncSession, user: User, message_id: UUID) -> None:

    done = await session.scalar(
        update(OwnerMessage)
        .where(OwnerMessage.id == message_id, OwnerMessage.done_at.is_(None))
        .values(done_by=user.id, done_at=func.now())
        .returning(OwnerMessage.id)
    )
    if done is None:
        raise ConflictError("This message is not in the list of open messages.")
    await session.commit()
