from typing import ClassVar

from backend.platform.events.publishing import EventPayload


class CallEnded(EventPayload):
    event_type: ClassVar[str] = "CallEnded"


class TextReceived(EventPayload):
    """The subject is the conversation, and the version is the ID of the message."""

    event_type: ClassVar[str] = "TextReceived"
