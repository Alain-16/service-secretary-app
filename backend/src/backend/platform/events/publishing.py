"""How a module announces that something happened."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.events.models import OutboxEvent
from backend.platform.logs import current_correlation_id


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
            # The request, call or event that caused this one.
            correlation_id=current_correlation_id(),
            schema_version=payload.schema_version,
            payload=payload.model_dump(mode="json"),
        )
    )
