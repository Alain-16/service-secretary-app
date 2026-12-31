"""How the receptionist finds a time and books a visit, in writing and on the phone."""

import asyncio
from collections.abc import Coroutine
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.assistant.harness.definition import AgentTool, ToolContext
from backend.business_setup.contract import Action
from backend.control.contract import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    BookingRequest,
    find_times,
    list_booking_requests,
    submit_action,
)
from backend.platform.errors import ConflictError

# The agent offers two or three. More would only make it slower.
TIMES_TO_SHOW = 12

# For another booking in the same conversation, that is busy at this moment.
SECONDS_TO_WAIT = 15

BOOKING = """\
- Offer to book if the customer wants a visit for a service that we offer. You need the
  service, a time, their name, the address and a phone number. Ask for what is missing,
  one or two things at a time.
- Before you say anything about free times, use find_times. Offer two or three of its
  times, and never another one. If the customer names a day, look at that day first. If
  nothing is free, look at the days after it.
- A time is a window, such as "between 10 and 12". The team arrives in that window.
- If the rules have zones, find the zone of the address, and send its id. If the service
  has zone_ids and that zone is not one of them, say that we do not do this there, and
  do not book. If you are not sure which zone it is, ask the customer.
- If the price is "needs_quote" or null, you may book a visit to look at the work. Say
  that the price comes after that.
- Before you use book_visit, repeat the service, the day and the window, the name and
  the address, and ask if it is right. Use it only after a clear yes to all of that.
- Send "start" exactly as find_times gave it.
- "may_text" says if we may send the confirmation as a text message to their phone
  number. It is true only if the customer said yes to that. Ask it together with the
  question if the details are right.
- Say that a visit is booked only if book_visit said so. If it said something else, tell
  the customer honestly what it said.
- "visits" are the ones from this conversation. If a visit is in it, it exists already,
  so do not book it again.
- If a tool says that booking is not possible now, take a message for the owner."""


class TimesQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(description="The id of the service in the rules")
    first_day: date
    last_day: date = Field(description="The same as first_day for one day")


class VisitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(description="The id of the service in the rules")
    start: AwareDatetime = Field(description="The start of a time from find_times")
    customer_name: str = Field(min_length=1)
    phone: str | None = Field(
        description=(
            "Where the team can reach the customer. null for the number that they are"
            " calling or writing from, if we know it"
        )
    )
    address: str = Field(min_length=1, description="Street, number and town")
    zone_id: str | None = Field(description="The id of the zone, if the rules have any")
    notes: str = Field(
        description="What the team must know about the work. Can be empty"
    )
    may_text: bool = Field(description="Did they agree to a text message?")


class Visit(BaseModel):
    """A visit from this conversation, as the agent sees it."""

    model_config = ConfigDict(extra="forbid")

    service_id: str
    start: str
    status: Literal["booked", "waits for the owner", "not clear yet"]


VISIT_STATUS = {
    ActionStatus.CONFIRMED: "booked",
    ActionStatus.NEEDS_APPROVAL: "waits for the owner",
}

# What the agent hears about a request that was not refused.
ANSWERS = {
    ActionStatus.CONFIRMED: "The visit is booked.",
    ActionStatus.NEEDS_APPROVAL: (
        "It is NOT booked yet. The owner must approve it first, and already has the"
        " request. The company will let the customer know."
    ),
}
NOT_CLEAR = (
    "We do not know if it is booked. Do not try it again, and do not say that it is"
    " booked. Say that a person will check it and contact the customer."
)


def create_booking_tools(
    conversation_id: UUID | None = None, phone_number: str | None = None
) -> tuple[AgentTool, ...]:
    """phone_number is the one that they call or write from, if we know it."""
    booker = VisitBooker(conversation_id, phone_number)
    return (
        AgentTool(
            name="find_times",
            description="Look up when a team is free for a service.",
            input_type=TimesQuestion,
            run=look_up_times,
        ),
        AgentTool(
            name="book_visit",
            description="Book a visit, after the customer said yes to all the details.",
            input_type=VisitRequest,
            run=booker.book,
            one_at_a_time=True,
        ),
    )


async def look_up_times(context: ToolContext, question: TimesQuestion) -> Any:
    async with context.session_factory() as session:
        windows = await find_times(
            session, question.service_id, question.first_day, question.last_day
        )
    if not windows:
        return "Nothing is free on these days. Look at other days."
    return {
        "times": [
            {
                "start": window.start.isoformat(),
                "say": write_window(window.start, window.end),
            }
            for window in windows[:TIMES_TO_SHOW]
        ],
        "there_are_more": len(windows) > TIMES_TO_SHOW,
    }


class VisitBooker:
    """Asks the gateway to book. It belongs to one conversation."""

    def __init__(self, conversation_id: UUID | None, phone_number: str | None) -> None:
        self.conversation_id = conversation_id
        self.phone_number = phone_number

    async def book(self, context: ToolContext, visit: VisitRequest) -> str:
        phone = visit.phone or self.phone_number
        if phone is None:
            raise ConflictError("We do not know their phone number. Ask for it")
        earlier = await self.list_earlier(context)
        for _second in range(SECONDS_TO_WAIT):
            # The customer wrote "yes" and then "thanks", so two agents work on this.
            if not any(request.is_busy for request in earlier):
                break
            await asyncio.sleep(1)
            earlier = await self.list_earlier(context)
        for request in earlier:
            is_same = (request.service_id, request.start) == (
                visit.service_id,
                visit.start,
            )
            if is_same and request.counts:
                return ANSWERS.get(request.status, NOT_CLEAR)

        details = visit.model_dump(mode="json") | {"phone": phone}
        action = ActionRequest(
            # The number makes a new attempt possible after a refused one. Two attempts
            # at the same moment get the same key, and then the gateway does only one.
            key=f"book-{self.conversation_id}-{len(earlier)}",
            action=Action.RESERVE_APPOINTMENT,
            target_id=self.conversation_id,
            input=details,
        )
        try:
            result = await finish_anyway(
                submit_action(context.session_factory, context.actor, action)
            )
        except ConflictError as error:
            # The gateway knows this key, but with other details.
            raise ConflictError(
                "Another booking of this customer is being made at this moment. Do not"
                " book again"
            ) from error
        if result.status in (ActionStatus.REJECTED, ActionStatus.FAILED):
            raise ConflictError(result.reason or "It was not booked")
        return ANSWERS.get(result.status, NOT_CLEAR)

    async def list_earlier(self, context: ToolContext) -> list[BookingRequest]:
        async with context.session_factory() as session:
            return await list_booking_requests(session, self.conversation_id)


_unfinished: set[asyncio.Task] = set()


async def finish_anyway(work: Coroutine[Any, Any, ActionResult]) -> ActionResult:
    """If the caller hangs up now, the agent stops. But the booking must still finish.

    Otherwise we would not know if it is in the calendar.
    """
    task = asyncio.create_task(work)
    # Python forgets a task that nobody holds on to, also if it is still busy.
    _unfinished.add(task)
    task.add_done_callback(_unfinished.discard)
    return await asyncio.shield(task)


async def list_visits(
    session: AsyncSession, conversation_id: UUID, timezone: ZoneInfo | None
) -> list[Visit]:
    """Return the visits of this conversation, but not the requests that failed."""
    return [
        Visit(
            service_id=request.service_id,
            start=write_moment(request.start.astimezone(timezone)),
            status=VISIT_STATUS.get(request.status, "not clear yet"),
        )
        for request in await list_booking_requests(session, conversation_id)
        if request.counts
    ]


def write_day(moment: datetime) -> str:
    """With the name of the day, because models make mistakes when they calculate it."""
    return f"{moment:%A} {moment.day} {moment:%B %Y}"


def write_window(start: datetime, end: datetime) -> str:
    return f"{write_day(start)}, between {start:%H:%M} and {end:%H:%M}"


def write_moment(moment: datetime) -> str:
    return f"{write_day(moment)}, {moment:%H:%M}"
