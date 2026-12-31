"""Google Calendar. Our app has its own Google address, and owners share with it."""

import json
import logging
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.httpx_client import AsyncAssertionClient
from joserfc.jwk import RSAKey

from backend.operations.scheduling.ports import (
    BusyTime,
    CalendarAccess,
    CalendarEvent,
    CalendarRefusedError,
    CalendarUnavailableError,
)

logger = logging.getLogger(__name__)

API_URL = "https://www.googleapis.com/calendar/v3"
# Read and write events, and ask when somebody is busy. Nothing else: we cannot delete
# or share a calendar.
PERMISSIONS = (
    "https://www.googleapis.com/auth/calendar.events"
    " https://www.googleapis.com/auth/calendar.freebusy"
)
TIMEOUT_SECONDS = 10

ALREADY_GONE = (httpx2.codes.NOT_FOUND, httpx2.codes.GONE)

# Google's names for what we may do in a calendar.
ACCESS = {
    "owner": CalendarAccess.WRITE,
    "writer": CalendarAccess.WRITE,
    "writerWithoutPrivateAccess": CalendarAccess.WRITE,
    "reader": CalendarAccess.READ,
    "freeBusyReader": CalendarAccess.READ,
}


class GoogleCalendar:
    """Does what CalendarPort in operations/scheduling asks for."""

    def __init__(self, client: AsyncAssertionClient, address: str) -> None:
        self.client = client
        self.address = address

    async def find_access(self, calendar_id: str) -> CalendarAccess:
        # The answer to a list of events also says what we may do in this calendar.
        response = await self.send(
            "GET", write_events_url(calendar_id), params={"maxResults": 1}
        )
        if response.status_code == httpx2.codes.NOT_FOUND:
            return CalendarAccess.NONE
        return ACCESS.get(read_answer(response).get("accessRole"), CalendarAccess.NONE)

    async def find_busy(
        self, calendar_ids: Sequence[str], start: datetime, end: datetime
    ) -> dict[str, list[BusyTime]]:
        # Google adds up everything: also events that repeat or take the whole day. An
        # event that is shown as "Free" does not count.
        question = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "items": [{"id": calendar_id} for calendar_id in calendar_ids],
        }
        response = await self.send("POST", f"{API_URL}/freeBusy", json=question)
        found = {}
        for calendar_id, answer in read_answer(response)["calendars"].items():
            if "errors" in answer:
                logger.warning("Google cannot read a calendar: %s", answer["errors"])
                continue
            found[calendar_id] = [
                BusyTime(
                    datetime.fromisoformat(busy["start"]),
                    datetime.fromisoformat(busy["end"]),
                )
                for busy in answer["busy"]
            ]
        return found

    async def add_event(self, calendar_id: str, event: CalendarEvent) -> None:
        url = write_events_url(calendar_id)
        details = {
            "id": event.id,
            "summary": event.title,
            "location": event.address,
            "description": event.description,
            "start": {"dateTime": event.start.isoformat()},
            "end": {"dateTime": event.end.isoformat()},
        }
        try:
            response = await self.send("POST", url, json=details)
        except CalendarUnavailableError:
            response = None  # perhaps Google saved it, and only the answer got lost
        if response is not None:
            # CONFLICT means that an event with this ID exists. Only we use this ID.
            if response.is_success or response.status_code == httpx2.codes.CONFLICT:
                return
            if response.is_client_error:
                logger.warning("Google refused a visit: %s", response.text)
                raise CalendarRefusedError
        if not await self.has_event(url, event.id):
            raise CalendarUnavailableError

    async def find_event(self, calendar_id: str, event_id: str) -> BusyTime | None:
        event = await self.read_event(write_events_url(calendar_id), event_id)
        if event is None or "dateTime" not in event["start"]:
            # Without a time, somebody made it an event for the whole day.
            return None
        return BusyTime(
            datetime.fromisoformat(event["start"]["dateTime"]),
            datetime.fromisoformat(event["end"]["dateTime"]),
        )

    async def remove_event(self, calendar_id: str, event_id: str) -> None:
        url = write_events_url(calendar_id)
        try:
            response = await self.send("DELETE", f"{url}/{event_id}")
        except CalendarUnavailableError:
            response = None  # perhaps Google did it, and only the answer got lost
        if response is not None:
            if response.is_success or response.status_code in ALREADY_GONE:
                return
            if response.is_client_error:
                logger.warning("Google refused to delete a visit: %s", response.text)
                raise CalendarRefusedError
        if await self.has_event(url, event_id):
            raise CalendarUnavailableError

    async def has_event(self, events_url: str, event_id: str) -> bool:
        return await self.read_event(events_url, event_id) is not None

    async def read_event(self, events_url: str, event_id: str) -> dict | None:
        response = await self.send("GET", f"{events_url}/{event_id}")
        if response.status_code in ALREADY_GONE:
            return None
        event = read_answer(response)
        # Google still shows a deleted event for some time, as "cancelled".
        return None if event.get("status") == "cancelled" else event

    async def send(self, method: str, url: str, **details: Any) -> httpx2.Response:
        try:
            return await self.client.request(method, url, **details)
        except (httpx2.HTTPError, AuthlibBaseError, ValueError) as error:
            # No connection, or Google does not accept our key.
            logger.warning("Google Calendar did not work: %r", error)
            raise CalendarUnavailableError from error

    async def close(self) -> None:
        await self.client.aclose()


def write_events_url(calendar_id: str) -> str:
    # quote() replaces characters such as "#", which would break the address.
    return f"{API_URL}/calendars/{quote(calendar_id, safe='')}/events"


def read_answer(response: httpx2.Response) -> dict:
    if response.is_success:
        return response.json()
    # Google explains the reason, for example that the Calendar API is switched off.
    logger.warning("Google Calendar said %d: %s", response.status_code, response.text)
    raise CalendarUnavailableError


def create_google_calendar(key_file: Path) -> GoogleCalendar:
    """Sign in with the key file from Google. The client renews its login by itself."""
    key = json.loads(key_file.read_text())
    client = AsyncAssertionClient(
        token_endpoint=key["token_uri"],
        issuer=key["client_email"],
        subject=None,  # we act as ourselves, and not as one of the client's people
        scope=PERMISSIONS,
        key=RSAKey.import_key(key["private_key"]),
        header={"alg": "RS256", "kid": key["private_key_id"]},
        timeout=TIMEOUT_SECONDS,
    )
    return GoogleCalendar(client, key["client_email"])
