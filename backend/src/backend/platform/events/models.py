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
