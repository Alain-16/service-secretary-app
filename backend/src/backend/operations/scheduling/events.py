from datetime import datetime
from typing import ClassVar

from backend.platform.events.publishing import EventPayload


class AppointmentConfirmed(EventPayload):
    """A visit is in the calendar. The subject is the ID of the visit."""

    event_type: ClassVar[str] = "AppointmentConfirmed"

    arrives_before: datetime  # the end of the arrival window


class AppointmentCancelled(EventPayload):
    """The subject is the ID of the cancellation, and not of the visit."""

    event_type: ClassVar[str] = "AppointmentCancelled"
