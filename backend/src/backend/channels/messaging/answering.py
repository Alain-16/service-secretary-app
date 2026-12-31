"""Answers text messages. The worker does this, so a phone call is never disturbed."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.contract import OwnerNote, write_call_summary
from backend.business_setup.contract import get_character, get_live_rules
from backend.channels.after_call import read_call, save_follow_up
from backend.channels.conversations import answer_message
from backend.channels.messaging.confirmation import needs_confirmation
from backend.channels.messaging.sms import SmsSender, TextRefusedError
from backend.channels.models import Message, Sender, TextThread
from backend.channels.owner_messages import save_note

logger = logging.getLogger(__name__)

HOURS_UNTIL_QUIET = 2

NOT_SENT = "We could not send this text to the customer. Please contact them:"
NOT_READ = "A customer stopped writing. Please read the conversation."


class TextDesk:
    """What the workflows in control/workflows/texting.py need from this area."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        model: Any,
        sender: SmsSender,
    ) -> None:
        self.session_factory = session_factory
        self.model = model
        self.sender = sender

    async def answer(self, message_id: int) -> int | None:
        """Write the reply and save it. Return its ID, or None if there is nothing to send."""
        async with self.session_factory() as session:
            message = await session.get_one(Message, message_id)
            thread = await session.get_one(TextThread, message.conversation_id)
            unsent = await find_unsent_reply(session, message)
            greeting = await write_greeting(session, message.conversation_id)
        if unsent is not None:
            return unsent  # we stopped between saving and sending
        reply = await answer_message(
            self.session_factory,
            self.model,
            message.conversation_id,
            message_id,
            thread.customer_number,
            greeting,
        )
        return reply.id if reply else None

    async def send(self, reply_id: int, is_last_try: bool) -> bool:
        """Return False if it did not work, and we should try it again later."""
        async with self.session_factory() as session:
            reply = await session.get_one(Message, reply_id)
            if reply.twilio_id is not None:
                return True  # it was sent already
            thread = await session.get_one(TextThread, reply.conversation_id)
            try:
                reply.twilio_id = await self.sender.send(
                    thread.customer_number, reply.text
                )
            except Exception as error:
                was_refused = isinstance(error, TextRefusedError)
                logger.warning("Text %d was not sent: %r", reply_id, error)
                if not was_refused and not is_last_try:
                    return False
                text = f"{NOT_SENT}\n{reply.text}"
                note = OwnerNote(name=None, contact=None, text=text, is_urgent=True)
                await save_note(
                    session, reply.conversation_id, note, thread.customer_number
                )
            await session.commit()
        return True

    async def needs_confirmation(self, visit_id: UUID) -> bool:
        async with self.session_factory() as session:
            return await needs_confirmation(session, visit_id)

    async def review_quiet_chat(self) -> bool:
        """Read one chat in which the customer stopped writing. False: there is none.

        Perhaps they wanted a visit and never finished. Then the owner must know it.
        """
        async with self.session_factory() as session:
            found = await find_quiet_thread(session)
            if found is None:
                return False
            thread, last_id, customer_wrote = found
            chat = await read_call(session, thread.conversation_id, channel="text")
        note = None
        if customer_wrote:
            result = await write_call_summary(
                self.session_factory, self.model, chat, f"review-{last_id}"
            )
            if result is not None:
                note = result.follow_up
            elif chat.message_for_owner is None:
                note = OwnerNote(
                    name=None, contact=None, text=NOT_READ, is_urgent=False
                )
        async with self.session_factory() as session:
            thread = await session.get_one(TextThread, thread.conversation_id)
            thread.reviewed_up_to = last_id
            if note is not None:
                await save_follow_up(
                    session, thread.conversation_id, note, thread.customer_number
                )
            await session.commit()
        return True


async def find_unsent_reply(session: AsyncSession, message: Message) -> int | None:
    return await session.scalar(
        select(Message.id)
        .where(
            Message.conversation_id == message.conversation_id,
            Message.id > message.id,
            Message.sender == Sender.RECEPTIONIST,
            Message.twilio_id.is_(None),
        )
        .order_by(Message.id)
        .limit(1)
    )


async def write_greeting(session: AsyncSession, conversation_id: UUID) -> str:
    """Our code writes the start of the first reply, so everybody reads that it is an AI."""
    wrote_before = await session.scalar(
        select(Message.id)
        .where(
            Message.conversation_id == conversation_id,
            Message.sender == Sender.RECEPTIONIST,
        )
        .limit(1)
    )
    if wrote_before is not None:
        return ""
    name = (await get_character(session)).name
    live = await get_live_rules(session)
    company = live.rulebook.profile.name if live else None
    of_company = f" of {company}" if company else ""
    return (
        f"This is {name}, the AI assistant{of_company}. Reply STOP to get no more"
        " texts.\n\n"
    )


async def find_quiet_thread(
    session: AsyncSession,
) -> tuple[TextThread, int, bool] | None:
    """Return the thread, its last message, and if the customer wrote anything new."""
    done = func.coalesce(TextThread.reviewed_up_to, 0)
    last_id = func.max(Message.id)
    customer_wrote = func.bool_or(Message.sender == Sender.CUSTOMER)
    row = (
        await session.execute(
            select(TextThread, last_id, customer_wrote)
            .join(Message, Message.conversation_id == TextThread.conversation_id)
            .where(Message.id > done)
            .group_by(TextThread.conversation_id)
            .having(
                func.max(Message.created_at)
                < datetime.now(UTC) - timedelta(hours=HOURS_UNTIL_QUIET)
            )
            .limit(1)
        )
    ).first()
    return tuple(row) if row else None
