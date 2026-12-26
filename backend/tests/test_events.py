"""Events must never get lost, and never be handled twice."""

import asyncio
from collections import Counter
from typing import ClassVar
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.events import delivery
from backend.platform.events.delivery import (
    Consumer,
    deliver_next,
    prepare_deliveries,
)
from backend.platform.events.models import DeliveryStatus, EventDelivery, OutboxEvent
from backend.platform.events.publishing import EventPayload, publish_event
from backend.platform.logs import correlation_id

pytestmark = pytest.mark.anyio


class VisitBooked(EventPayload):
    event_type: ClassVar[str] = "VisitBooked"
    visit_id: UUID


def announce_visit(session: AsyncSession) -> None:
    visit_id = uuid4()
    publish_event(
        session,
        VisitBooked(visit_id=visit_id),
        source="test",
        subject_id=visit_id,
        source_version=1,
    )


async def announce_and_save(session_factory, how_many: int = 1) -> None:
    async with session_factory() as session:
        for _ in range(how_many):
            announce_visit(session)
        await session.commit()


async def deliver_all(session_factory, *consumers: Consumer) -> None:
    await prepare_deliveries(session_factory, consumers)
    while await deliver_next(session_factory, consumers):
        pass


async def find_delivery(session_factory, consumer: str) -> EventDelivery:
    async with session_factory() as session:
        found = select(EventDelivery).where(EventDelivery.consumer == consumer)
        return (await session.scalars(found)).one()


async def test_an_unsaved_change_is_not_announced(session_factory) -> None:
    async with session_factory() as session:
        announce_visit(session)
        await session.rollback()
    async with session_factory() as session:
        assert (await session.scalars(select(OutboxEvent))).all() == []


async def test_four_workers_handle_each_event_once(session_factory) -> None:
    handled: Counter[UUID] = Counter()

    async def count(session: AsyncSession, event: OutboxEvent) -> None:
        await asyncio.sleep(0.005)
        handled[event.event_id] += 1

    await announce_and_save(session_factory, how_many=40)
    consumer = Consumer("count", "VisitBooked", count)
    await asyncio.gather(*(deliver_all(session_factory, consumer) for _ in range(4)))
    assert len(handled) == 40
    assert set(handled.values()) == {1}


async def test_a_broken_consumer_is_undone_and_does_not_stop_others(
    session_factory,
) -> None:
    handled = []

    async def works(session: AsyncSession, event: OutboxEvent) -> None:
        handled.append(event.event_id)

    async def breaks(session: AsyncSession, event: OutboxEvent) -> None:
        announce_visit(session)
        await session.flush()
        raise RuntimeError("Pretend problem")

    await announce_and_save(session_factory)
    await deliver_all(
        session_factory,
        Consumer("breaks", "VisitBooked", breaks),
        Consumer("works", "VisitBooked", works),
    )
    assert len(handled) == 1
    broken = await find_delivery(session_factory, "breaks")
    assert broken.status is DeliveryStatus.WAITING
    assert broken.last_error == "RuntimeError"
    async with session_factory() as session:
        # The event that the broken consumer tried to announce is gone.
        assert len((await session.scalars(select(OutboxEvent))).all()) == 1


async def test_delivery_gives_up_after_the_last_attempt(session_factory) -> None:
    async def breaks(session: AsyncSession, event: OutboxEvent) -> None:
        raise RuntimeError("Pretend problem")

    consumer = Consumer("breaks", "VisitBooked", breaks)
    await announce_and_save(session_factory)
    await prepare_deliveries(session_factory, [consumer])
    async with session_factory() as session:
        almost = delivery.MAX_ATTEMPTS - 1
        await session.execute(update(EventDelivery).values(failed_attempts=almost))
        await session.commit()
    await deliver_all(session_factory, consumer)
    broken = await find_delivery(session_factory, "breaks")
    assert broken.status is DeliveryStatus.FAILED


async def test_a_consumer_that_hangs_is_stopped(session_factory, monkeypatch) -> None:
    async def hangs(session: AsyncSession, event: OutboxEvent) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(delivery, "HANDLER_TIMEOUT_SECONDS", 0.05)
    await announce_and_save(session_factory)
    await deliver_all(session_factory, Consumer("hangs", "VisitBooked", hangs))
    assert (await find_delivery(session_factory, "hangs")).last_error == "TimeoutError"


async def test_everything_with_one_cause_has_the_same_id(session_factory) -> None:
    async def announces_more(session: AsyncSession, event: OutboxEvent) -> None:
        announce_visit(session)

    cause = uuid4()
    correlation_id.set(cause)
    await announce_and_save(session_factory)
    correlation_id.set(None)  # The worker is another process: it knows nothing.
    consumer = Consumer("more", "VisitBooked", announces_more)
    await prepare_deliveries(session_factory, [consumer])
    await deliver_next(session_factory, [consumer])
    async with session_factory() as session:
        ids = (await session.scalars(select(OutboxEvent.correlation_id))).all()
    assert ids == [cause, cause]
