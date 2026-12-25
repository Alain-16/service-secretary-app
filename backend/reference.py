"""
REFERENCE FILE - for reading only. The application never imports this file.

UNIT 4: Event delivery
    BLOCK 1: The outbox
    BLOCK 2: Delivering events
    BLOCK 3: The worker process

Finish and check one block before you start the next. Every file is shown
complete. Search for "BLOCK 2 -" to jump ahead.

THE PROBLEM
    When a visit is booked, several parts of the app must react: "jobs" prepares
    the work, "channels" sends a text, "insights" counts it. If "scheduling"
    called each of them, it would have to know them all, and one broken part
    would break the booking itself.

    So "scheduling" only announces: "this visit was booked". That is an EVENT.
    The others, called CONSUMERS, listen for it (rule D3 of the architecture).

THE DANGER
    Imagine that we save the booking, and the power fails before we announce it.
    The customer is booked, but nobody prepares the job or sends the text.

THE SOLUTION: AN OUTBOX
    We save the booking AND the event in PostgreSQL, in one commit. Either both
    exist or neither does. A separate process, the worker, delivers it later.

    booking + event  --one commit-->  outbox_events
                                          |
                                   worker, every second
                                          |
                        +-----------------+-----------------+
                        v                 v                 v
                      jobs            channels          insights
                 (each delivery is one row in event_deliveries)

GOOD TO KNOW
    No part of the app publishes a real event yet. The first ones come with
    approvals in step 3 of the build order. Until then, a small demo proves that
    the delivery works.
"""


# =============================================================================
# BLOCK 1 - THE OUTBOX
#
# WHY
#   An event must never exist without its change, and a change must never happen
#   without its event.
#
# WHAT
#   1. Two tables: the events, and who must still receive them.
#   2. publish_event(): the one function that modules use to announce something.
#
# INSTALL
#   Nothing new in this whole unit.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 1: src/backend/platform/events/__init__.py
#
# NEW. Leave it empty.
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# FILE 2: src/backend/platform/events/models.py
#
# NEW.
# -----------------------------------------------------------------------------

"""Database tables for events and their delivery."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum, ForeignKey, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class OutboxEvent(Base):
    """One thing that happened, waiting to be told to other parts of the app.

    The name comes from an outbox on a desk: letters wait there until someone
    collects them.
    """

    __tablename__ = "outbox_events"

    # An index is like the index of a book: it makes finding rows fast. This one
    # contains only the waiting events, so it stays small as old events pile up.
    __table_args__ = (
        Index(
            "ix_outbox_events_waiting",
            "occurred_at",
            postgresql_where=text("prepared_at IS NULL"),
        ),
    )

    event_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # What happened, for example "AppointmentConfirmed".
    event_type: Mapped[str]
    # The module that published it, for example "scheduling".
    source: Mapped[str]
    # The record it is about, for example the ID of the appointment.
    subject_id: Mapped[UUID]
    # The version of that record. Events can arrive in the wrong order, so a
    # consumer uses this to ignore news that is older than what it knows.
    source_version: Mapped[int]
    # The same ID on everything that one call or click caused.
    correlation_id: Mapped[UUID]
    # The version of the payload's format, in case we change its fields later.
    schema_version: Mapped[int]
    # The details, stored as JSON.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When the worker made the list of who must receive it. Empty = not yet.
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryStatus(StrEnum):
    WAITING = "waiting"
    DONE = "done"
    # We stopped trying. A person has to look at it.
    FAILED = "failed"


class EventDelivery(Base):
    """One event for one consumer. If one consumer fails, the others go on."""

    __tablename__ = "event_deliveries"
    __table_args__ = (
        Index(
            "ix_event_deliveries_waiting",
            "next_attempt_at",
            postgresql_where=text("status = 'waiting'"),
        ),
    )

    # Two columns together form the primary key. So PostgreSQL itself refuses a
    # second delivery of the same event to the same consumer.
    event_id: Mapped[UUID] = mapped_column(
        ForeignKey("outbox_events.event_id"), primary_key=True
    )
    consumer: Mapped[str] = mapped_column(primary_key=True)

    status: Mapped[DeliveryStatus] = mapped_column(
        Enum(
            DeliveryStatus,
            native_enum=False,
            length=30,
            values_callable=lambda statuses: [status.value for status in statuses],
        ),
        default=DeliveryStatus.WAITING,
    )
    failed_attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Only the kind of error, such as "TimeoutError". The full message can
    # contain personal details, so it does not belong in this table.
    last_error: Mapped[str | None]


# -----------------------------------------------------------------------------
# FILE 3: migrations/env.py
#
# REPLACE the whole file. New: the import of the event models. Without that line
# Alembic does not see the new tables, and the migration comes out empty.
# -----------------------------------------------------------------------------

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

# This import looks unused, but it is needed: a table joins Base.metadata only
# when its file is imported. Every new models.py must be added here.
from backend.platform.events import models as event_models  # noqa: F401
from backend.platform.identity import models as identity_models  # noqa: F401
from backend.platform.database import Base
from backend.platform.settings import Settings

# Show Alembic's messages in the terminal, as described in alembic.ini.
fileConfig(context.config.config_file_name)

# A normal engine, not an async one. A migration is one command that runs and
# ends, so there is no other work to do while it waits.
engine = create_engine(Settings().database_url.get_secret_value())

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    # A transaction means all or nothing: if a migration fails halfway,
    # PostgreSQL undoes the part that was already done.
    with context.begin_transaction():
        context.run_migrations()


# -----------------------------------------------------------------------------
# FILE 4: src/backend/platform/events/publishing.py
#
# NEW.
# -----------------------------------------------------------------------------

"""How a module announces that something happened."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.events.models import OutboxEvent


class EventPayload(BaseModel):
    """The parent of every event's details. Each module's events.py uses it.

    Put IDs in it, not names, phone numbers or addresses. Events are kept, and
    a consumer can look up the current details with the ID.
    """

    # ClassVar means: one value for the whole class, not a field of the details.
    event_type: ClassVar[str]
    schema_version: ClassVar[int] = 1


def publish_event(
    session: AsyncSession,
    payload: EventPayload,
    *,
    source: str,
    subject_id: UUID,
    source_version: int,
    correlation_id: UUID,
) -> None:
    """Put an event in the outbox. It is saved when the caller commits.

    There is no commit here, on purpose. The change and its event must be saved
    in the same commit: either both exist, or neither does.
    """
    session.add(
        OutboxEvent(
            event_type=payload.event_type,
            source=source,
            subject_id=subject_id,
            source_version=source_version,
            correlation_id=correlation_id,
            schema_version=payload.schema_version,
            payload=payload.model_dump(mode="json"),
        )
    )


# =============================================================================
# STEP 5 - Save all files, then create the migration:
#
#     uv run alembic revision --autogenerate -m "add events"
#
# READ the new file. upgrade() must create outbox_events and event_deliveries.
# Then apply it:
#
#     uv run alembic upgrade head
#
# CHECK BLOCK 1
#
#     uv run alembic check         Expected: "No new upgrade operations detected."
# =============================================================================


# =============================================================================
# BLOCK 2 - DELIVERING EVENTS
#
# WHY
#   Things go wrong: a consumer has a mistake, the database restarts, the server
#   loses power. No event may get lost, and one broken consumer may not stop the
#   others.
#
# HOW ONE ROUND WORKS (about once per second)
#   1. prepare_deliveries: for each new event, write one row per consumer.
#   2. deliver_next: take one delivery that is due, and call the consumer.
#   3. It worked: mark it "done", in the same commit as the consumer's changes.
#      It failed: undo everything, and try again later.
#
# THE IMPORTANT TRICK
#   "Done" and the consumer's changes are saved together. So after a power cut,
#   either both are saved or the delivery starts again from the beginning.
#
#   This protects only changes in OUR database. If a consumer sent a text message
#   and the power failed before the commit, the message would be sent twice.
#   That is why consumers do not call outside systems. They start a workflow,
#   which we build in step 3.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 6: src/backend/platform/events/delivery.py
#
# NEW.
# -----------------------------------------------------------------------------

"""Takes events out of the outbox and gives them to their consumers."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.platform.events.models import DeliveryStatus, EventDelivery, OutboxEvent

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
                EventDelivery.next_attempt_at <= datetime.now(UTC),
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


# -----------------------------------------------------------------------------
# FILE 7: demo_events.py
#
# NEW and TEMPORARY. Put it directly in backend/. Delete it after the check.
# -----------------------------------------------------------------------------

"""TEMPORARY demo of event delivery. Delete this file after the checks.

It pretends that one module books a visit and that two others react to it.
"""

import asyncio
import logging
from typing import ClassVar
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.events.delivery import Consumer, run_event_delivery
from backend.platform.events.models import EventDelivery, OutboxEvent
from backend.platform.events.publishing import EventPayload, publish_event
from backend.platform.settings import Settings


class DemoVisitBooked(EventPayload):
    event_type: ClassVar[str] = "DemoVisitBooked"
    visit_id: UUID


job_attempts = 0


async def send_text(session: AsyncSession, event: OutboxEvent) -> None:
    details = DemoVisitBooked.model_validate(event.payload)
    print(f"TEXT: confirmation for visit {details.visit_id}")


async def prepare_job(session: AsyncSession, event: OutboxEvent) -> None:
    global job_attempts
    job_attempts += 1
    if job_attempts < 3:
        raise RuntimeError("Pretend problem")
    print(f"JOB: prepared, on attempt {job_attempts}")


CONSUMERS = [
    Consumer("demo.send_text", DemoVisitBooked.event_type, send_text),
    Consumer("demo.prepare_job", DemoVisitBooked.event_type, prepare_job),
]


def book_visit(session: AsyncSession) -> None:
    visit_id = uuid4()
    publish_event(
        session,
        DemoVisitBooked(visit_id=visit_id),
        source="demo",
        subject_id=visit_id,
        source_version=1,
        correlation_id=uuid4(),
    )


async def main() -> None:
    engine = create_database_engine(Settings().database_url.get_secret_value())
    session_factory = create_session_factory(engine)

    async with session_factory() as session:
        book_visit(session)
        await session.commit()  # This booking is saved, so its event is too.
    async with session_factory() as session:
        book_visit(session)
        await session.rollback()  # This one failed, so nobody may hear of it.

    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(10, stop.set)
    await run_event_delivery(session_factory, CONSUMERS, stop)

    demo_events = select(OutboxEvent.event_id).where(OutboxEvent.source == "demo")
    async with session_factory() as session:
        rows = await session.scalars(
            select(EventDelivery).where(EventDelivery.event_id.in_(demo_events))
        )
        for row in rows:
            print(f"{row.consumer}: {row.status}, failed {row.failed_attempts} times")
        # Remove the demo's rows again.
        await session.execute(
            delete(EventDelivery).where(EventDelivery.event_id.in_(demo_events))
        )
        await session.execute(delete(OutboxEvent).where(OutboxEvent.source == "demo"))
        await session.commit()
    await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)  # Hide the pretend problem.
    asyncio.run(main())


# =============================================================================
# CHECK BLOCK 2 - run inside backend/. It takes about 10 seconds:
#
#     uv run python demo_events.py
#
# Expected:
#
#     TEXT: confirmation for visit ...
#     JOB: prepared, on attempt 3
#     demo.send_text: done, failed 0 times
#     demo.prepare_job: done, failed 2 times
#
# What this proves:
#   - Only ONE text was sent, although we tried to book two visits. The second
#     booking was not saved, so nobody heard about it.
#   - The job consumer failed twice and was tried again, without anyone's help.
#   - The text did not have to wait for the broken job consumer.
#
# Now delete demo_events.py.
# =============================================================================


# =============================================================================
# BLOCK 3 - THE WORKER PROCESS
#
# WHY
#   The architecture has three processes: api, worker and voice. The API answers
#   people and must be fast. The worker does the work behind the scenes, so slow
#   work never makes a page slow.
#
#   Only one worker may run on each server (rule T5). Events would survive two
#   workers, but the workflows of step 3 would not.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 8: src/backend/entrypoints/worker.py
#
# NEW.
# -----------------------------------------------------------------------------

"""Starts the worker process: python -m backend.entrypoints.worker"""

import asyncio
import logging
import signal

from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.events.delivery import Consumer, run_event_delivery
from backend.platform.settings import Settings

logger = logging.getLogger(__name__)

# Every consumer in the system is listed here, so you can see in one place who
# reacts to what. The list is empty until the first module needs an event.
CONSUMERS: list[Consumer] = []


async def run_worker() -> None:
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())

    # Ctrl+C sends SIGINT, and a server that restarts us sends SIGTERM. Both now
    # mean: finish the delivery you are busy with, then stop.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(stop_signal, stop.set)

    logger.info("Worker started with %d consumers", len(CONSUMERS))
    try:
        await run_event_delivery(create_session_factory(engine), CONSUMERS, stop)
    finally:
        await engine.dispose()
    logger.info("Worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(run_worker())


# -----------------------------------------------------------------------------
# FILE 9: README.md
#
# ADD the first text below the steps of "Start it on your computer", and the
# table row below the row of platform/identity/.
# -----------------------------------------------------------------------------

README_STEP = """
6. `uv run python -m backend.entrypoints.worker` starts the worker, in a second
   terminal. It delivers events between the parts of the app.
"""

README_ROW = """
| `src/backend/platform/events/` | Events: how modules tell each other what happened |
"""


# =============================================================================
# CHECK BLOCK 3 - run inside backend/
#
# 1. Start the worker.             Expected: "Worker started with 0 consumers"
#
#        uv run python -m backend.entrypoints.worker
#
# 2. In a second terminal, restart the database:
#
#        docker compose restart database
#
#    Expected: the worker keeps running. It may print "Database is not reachable"
#    once or twice.
#
# 3. Press Ctrl+C in the worker's terminal.
#    Expected: "Worker stopped", without a long error.
# =============================================================================
