from typing import ClassVar

from backend.platform.events.publishing import EventPayload


class DocumentUploaded(EventPayload):
    event_type: ClassVar[str] = "DocumentUploaded"
