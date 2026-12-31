"""What booking needs from a calendar. The code for Google is in integrations/."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class CalendarAccess(StrEnum):
    NONE = "none"  # it does not exist, or nobody shared it with us
    READ = "read"
    WRITE = "write"


class CalendarUnavailableError(Exception):
    """The calendar did not answer, or refused the question. We know nothing."""


class CalendarRefusedError(Exception):
    """The calendar clearly said no, so nothing was changed."""


@dataclass(frozen=True)
class CalendarEvent:
    # Lowercase letters a to v and digits. With our own ID we can find it again.
    id: str
    title: str
    start: datetime
    end: datetime
    address: str
    description: str


@dataclass(frozen=True)
class BusyTime:
    start: datetime
    end: datetime


class CalendarPort(Protocol):
    """Every calendar product that we connect must be able to do this."""

    # The owner shares a calendar with this email address.
    address: str

    async def find_access(self, calendar_id: str) -> CalendarAccess: ...

    async def find_busy(
        self, calendar_ids: Sequence[str], start: datetime, end: datetime
    ) -> dict[str, list[BusyTime]]:
        """A calendar that we cannot read is missing in the answer. It is not free."""
        ...

    async def find_event(self, calendar_id: str, event_id: str) -> BusyTime | None:
        """Return when the event is. None: it does not exist, or somebody deleted it."""
        ...

    async def remove_event(self, calendar_id: str, event_id: str) -> None:
        """Return only if the event is gone for certain. The same errors as add_event."""
        ...

    async def add_event(self, calendar_id: str, event: CalendarEvent) -> None:
        """Return only if the event is in the calendar for certain.

        CalendarRefusedError: it is not there. CalendarUnavailableError: we do not know.
        """
        ...
