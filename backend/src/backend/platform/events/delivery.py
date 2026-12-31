"""Takes events out of the outbox and gives them to their consumers."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.platform.events.models import DeliveryStatus, EventDelivery, OutboxEvent
from backend.platform.logs import correlation_id

logger = logging.getLogger(__name__)

SECONDS_BETWEEN_CHECKS = 1
SECONDS_TO_WAIT_FOR_DATABASE = 5
HANDLER_TIMEOUT_SECONDS = 30
# The wait doubles after each failure: 2, 4, 8 seconds and so on. Twelve
# attempts take a bit more than an hour in total.
MAX_ATTEMPTS = 12

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Consumer:
    """Code that wants to know when one type of event happens.

    handle receives an open session and the event. It must follow three rules:
    - Do not call commit() or rollback(). The delivery code does that.
    - Be ready to receive the same event again.
    - Be quick, and do not call outside systems. Start a workflow for that.
    """

    # Saved in the database, so do not rename it later.
    name: str
    event_type: str
    handle: Callable[[AsyncSession, OutboxEvent], Awaitable[None]]


async def prepare_deliveries(
    session_factory: SessionFactory, consumers: Sequence[Consumer]
) -> None:
    """Write down, for each new event, which consumers must receive it."""
    async with session_factory() as session:
        # skip_locked: if another worker is busy with a row, take other rows
        # instead of waiting for it.
        events = await session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.prepared_at.is_(None))
            .order_by(OutboxEvent.occurred_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        for event in events:
            event.prepared_at = datetime.now(UTC)
            session.add_all(
                EventDelivery(event_id=event.event_id, consumer=consumer.name)
                for consumer in consumers
                if consumer.event_type == event.event_type
            )
        await session.commit()


async def deliver_next(
    session_factory: SessionFactory, consumers: Sequence[Consumer]
) -> bool:
    """Do one delivery that is due. Returns False if there was nothing to do."""
    handlers = {consumer.name: consumer.handle for consumer in consumers}

    async with session_factory() as session:
        delivery = await session.scalar(
            select(EventDelivery)
            .where(
                EventDelivery.status == DeliveryStatus.WAITING,
                # The database wrote this time, so ask its clock. Ours can differ a bit.
                EventDelivery.next_attempt_at <= func.now(),
                EventDelivery.consumer.in_(handlers),
            )
            .order_by(EventDelivery.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if delivery is None:
            return False

        event_id, consumer = delivery.event_id, delivery.consumer
        event = await session.get_one(OutboxEvent, event_id)
        # Logs and new events from this consumer get the ID of the original cause.
        correlation_id.set(event.correlation_id)

        # "Done" and the consumer's own changes are saved by the same commit.
        # If the computer stops halfway, PostgreSQL saves neither of them, and
        # the delivery is simply done again.
        delivery.status = DeliveryStatus.DONE
        try:
            async with asyncio.timeout(HANDLER_TIMEOUT_SECONDS):
                await handlers[consumer](session, event)
            await session.commit()
            return True
        # Catching every error is right here: a mistake in one consumer must
        # not stop the deliveries to all the others.
        except Exception as error:
            logger.exception("%s could not handle event %s", consumer, event_id)
            await session.rollback()
            error_name = type(error).__name__

    await record_failure(session_factory, event_id, consumer, error_name)
    return True


async def record_failure(
    session_factory: SessionFactory, event_id: UUID, consumer: str, error_name: str
) -> None:
    """Plan the next attempt, or give up after the last one."""
    async with session_factory() as session:
        delivery = await session.get_one(EventDelivery, (event_id, consumer))
        delivery.failed_attempts += 1
        delivery.last_error = error_name
        if delivery.failed_attempts >= MAX_ATTEMPTS:
            delivery.status = DeliveryStatus.FAILED
            logger.error("Gave up: %s never handled event %s", consumer, event_id)
        else:
            wait = timedelta(seconds=2**delivery.failed_attempts)
            delivery.next_attempt_at = datetime.now(UTC) + wait
        await session.commit()


async def run_event_delivery(
    session_factory: SessionFactory,
    consumers: Sequence[Consumer],
    stop: asyncio.Event,
) -> None:
    """Keep delivering until someone calls stop.set()."""
    while not stop.is_set():
        pause = SECONDS_BETWEEN_CHECKS
        try:
            await prepare_deliveries(session_factory, consumers)
            if await deliver_next(session_factory, consumers):
                continue  # There may be more, so look again immediately.
        except OperationalError as error:
            logger.warning("Database is not reachable: %s", error)
            pause = SECONDS_TO_WAIT_FOR_DATABASE

        # Sleep, but wake up at once if we are asked to stop.
        try:
            await asyncio.wait_for(stop.wait(), pause)
        except TimeoutError:
            pass
