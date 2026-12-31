"""Which conversation belongs to a phone number that we text with."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.channels.models import Conversation, Message, TextThread

# A customer may answer our confirmation weeks later, and then we still know the visit.
DAYS_TO_CONTINUE = 60
THREADS_TO_SHOW = 50


async def lock_number(session: AsyncSession, number: str) -> None:
    """Until the commit, nobody else can start a thread with this number."""
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(number))))


async def find_or_start_thread(session: AsyncSession, number: str) -> TextThread:
    """Call lock_number first."""
    newest = await session.scalar(
        select(TextThread)
        .where(TextThread.customer_number == number)
        .order_by(TextThread.started_at.desc())
        .limit(1)
    )
    if newest is not None:
        last_message_at = await session.scalar(
            select(func.max(Message.created_at)).where(
                Message.conversation_id == newest.conversation_id
            )
        )
        oldest = datetime.now(UTC) - timedelta(days=DAYS_TO_CONTINUE)
        if last_message_at is None or last_message_at > oldest:
            return newest
    conversation = Conversation()
    session.add(conversation)
    await session.flush()
    return await start_thread(session, number, conversation.id)


async def start_thread(
    session: AsyncSession, number: str, conversation_id: UUID
) -> TextThread:
    """From now on, texts from this number belong to this conversation."""
    thread = TextThread(conversation_id=conversation_id, customer_number=number)
    session.add(thread)
    await session.flush()
    return thread


async def list_threads(session: AsyncSession) -> Sequence[TextThread]:
    """Return the last ones, the newest first."""
    return (
        await session.scalars(
            select(TextThread)
            .order_by(TextThread.started_at.desc())
            .limit(THREADS_TO_SHOW)
        )
    ).all()
