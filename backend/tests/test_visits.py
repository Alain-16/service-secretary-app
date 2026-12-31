"""Booking a visit, through the real gateway and with a pretend calendar."""

import asyncio
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from conftest import Login
from fastapi import FastAPI
from sqlalchemy import func, select, text
from test_free_times import SETTINGS, VANCOUVER, write_rules

from backend.business_setup.contract import Action, AgentName, get_live_rules
from backend.business_setup.permissions import grant
from backend.business_setup.versions import publish, save_draft
from backend.control import booking
from backend.control.contract import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    AgentActor,
    submit_action,
)
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.control.models import ApprovalRequest, ExceptionCase
from backend.entrypoints import api, voice
from backend.entrypoints.booking_action import register_booking
from backend.operations.scheduling.booking_settings import (
    BookingSettings,
    choose_booking_settings,
)
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import (
    BusyTime,
    CalendarEvent,
    CalendarRefusedError,
    CalendarUnavailableError,
)
from backend.operations.scheduling.visits import BOOKING_LOCK
from backend.platform.identity.models import User

pytestmark = pytest.mark.anyio

ZONES = [{"id": "kelowna", "name": "Kelowna"}, {"id": "vernon", "name": "Vernon"}]


def next_monday(hour: int) -> datetime:
    """Always at least a week from now, because the gateway uses the real time."""
    today = datetime.now(VANCOUVER).replace(hour=hour, minute=0, second=0)
    return (today + timedelta(days=14 - today.weekday())).replace(microsecond=0)


class MemoryCalendar:
    """Remembers its events, as Google does. It is a little slow, also like Google."""

    address = "secretary@example.com"

    def __init__(self) -> None:
        self.events: dict[str, list[CalendarEvent]] = {"one@x.com": []}
        self.cannot_read = False
        self.problem: Exception | None = None
        self.cannot_remove: Exception | None = None

    async def find_busy(self, calendar_ids, start, end) -> dict[str, list[BusyTime]]:
        if self.cannot_read:
            raise CalendarUnavailableError
        await asyncio.sleep(0.02)
        return {
            name: [BusyTime(event.start, event.end) for event in self.events[name]]
            for name in calendar_ids
        }

    async def find_event(self, calendar_id: str, event_id: str) -> BusyTime | None:
        if self.cannot_read:
            raise CalendarUnavailableError
        for event in self.events[calendar_id]:
            if event.id == event_id:
                return BusyTime(event.start, event.end)
        return None

    async def remove_event(self, calendar_id: str, event_id: str) -> None:
        await asyncio.sleep(0.02)
        if self.cannot_remove is not None:
            raise self.cannot_remove
        self.events[calendar_id] = [
            event for event in self.events[calendar_id] if event.id != event_id
        ]

    async def add_event(self, calendar_id: str, event: CalendarEvent) -> None:
        await asyncio.sleep(0.02)
        if self.problem is not None:
            raise self.problem
        self.events[calendar_id].append(event)


@pytest.fixture
async def calendar(login: Login, session_factory, monkeypatch) -> MemoryCalendar:
    """The company is ready for bookings: rules, one team, settings and permission."""
    await login("ana@example.com")
    async with session_factory() as session:
        user = await session.scalar(select(User))
        draft = await save_draft(session, user, write_rules(), [], [], None)
        await publish(session, user, draft)
        session.add(Team(name="One", calendar_id="one@x.com", added_by=user.id))
        await choose_booking_settings(session, user, SETTINGS)
        await grant(session, user, Action.RESERVE_APPOINTMENT, AgentName.RECEPTIONIST)
    fake = MemoryCalendar()
    # So that monkeypatch removes our action after the test.
    monkeypatch.setitem(REGISTERED_ACTIONS, Action.RESERVE_APPOINTMENT, None)
    monkeypatch.setattr(booking, "_find_times", None)
    monkeypatch.setattr(booking, "_find_visit", None)
    for action in (Action.CANCEL_APPOINTMENT, Action.RESCHEDULE_APPOINTMENT):
        monkeypatch.setitem(REGISTERED_ACTIONS, action, None)
    register_booking(fake)
    return fake


async def book(session_factory, key: str | None = None, **changes) -> ActionResult:
    details = {
        "service_id": "drain",
        "start": next_monday(10).isoformat(),
        "customer_name": "Kim Lund",
        "phone": "250-555-0133",
        "address": "12 Lake Road, Kelowna",
    }
    request = ActionRequest(
        key=key or str(uuid4()),
        action=Action.RESERVE_APPOINTMENT,
        target_id=None,
        input=details | changes,
    )
    return await submit_action(
        session_factory, AgentActor(AgentName.RECEPTIONIST), request
    )


async def test_a_visit_is_booked(session_factory, calendar: MemoryCalendar) -> None:
    result = await book(
        session_factory, service_id="deep", notes="The dog is friendly."
    )
    assert result.status is ActionStatus.CONFIRMED
    [event] = calendar.events["one@x.com"]
    assert event.id == result.action_id.hex
    assert event.title == "Deep cleaning: Kim Lund"
    # The team is busy for four hours, but arrives within the first two.
    assert (event.start, event.end) == (next_monday(10), next_monday(14))
    assert event.address == "12 Lake Road, Kelowna"
    assert event.description == (
        "The customer expects you between 10:00 and 12:00.\n"
        "Customer: Kim Lund\n"
        "Phone: 250-555-0133\n"
        "Notes: The dog is friendly.\n"
        "Booked by the AI receptionist."
    )
    async with session_factory() as session:
        team = await session.scalar(select(Team))
    assert result.result_ref == str(team.id)


async def test_the_same_request_twice(session_factory, calendar) -> None:
    first = await book(session_factory, key="same")
    second = await book(session_factory, key="same")
    assert (second.status, second.replayed) == (first.status, True)
    assert len(calendar.events["one@x.com"]) == 1


async def test_two_customers_at_the_same_moment(session_factory, calendar) -> None:
    results = await asyncio.gather(*(book(session_factory) for _ in range(4)))
    assert sorted(result.status for result in results) == [
        ActionStatus.CONFIRMED,
        *[ActionStatus.FAILED] * 3,
    ]
    assert len(calendar.events["one@x.com"]) == 1


async def test_the_second_team_is_used(session_factory, calendar) -> None:
    async with session_factory() as session:
        user = await session.scalar(select(User))
        session.add(Team(name="Two", calendar_id="two@x.com", added_by=user.id))
        await session.commit()
    calendar.events["two@x.com"] = []
    results = await asyncio.gather(*(book(session_factory) for _ in range(3)))
    assert [result.status for result in results].count(ActionStatus.CONFIRMED) == 2
    assert [len(events) for events in calendar.events.values()] == [1, 1]


async def test_the_time_was_taken_meanwhile(session_factory, calendar) -> None:
    await book(session_factory)
    late = await book(session_factory)
    assert late.status is ActionStatus.REJECTED
    assert "Offer another time" in late.reason
    assert (
        await book(session_factory, start=next_monday(12).isoformat())
    ).status is ActionStatus.CONFIRMED


@pytest.mark.parametrize(
    "changes",
    [
        {"start": next_monday(11).isoformat()},  # we never offered this one
        {"start": next_monday(20).isoformat()},
        {"start": (next_monday(10) - timedelta(days=28)).isoformat()},
        {"start": "2027-01-11T10:00:00"},  # in which timezone?
        {"service_id": "roof"},
        {"address": " "},
        {"phone": None},
        {"price": 10},
    ],
)
async def test_what_is_never_booked(session_factory, calendar, changes: dict) -> None:
    assert (await book(session_factory, **changes)).status is ActionStatus.REJECTED
    assert calendar.events == {"one@x.com": []}


async def test_only_in_our_area(session_factory, calendar) -> None:
    rules = write_rules(
        zones=ZONES,
        services=[
            {"id": "drain", "name": "Drain", "offered": True, "zone_ids": ["kelowna"]},
            {"id": "deep", "name": "Deep cleaning", "offered": True},
        ],
    )
    async with session_factory() as session:
        user = await session.scalar(select(User))
        live = await get_live_rules(session)
        draft = await save_draft(session, user, rules, [], [], live.version)
        await publish(session, user, draft)

    async def try_it(service: str, zone: str | None) -> ActionStatus:
        return (await book(session_factory, service_id=service, zone_id=zone)).status

    for service, zone in (("drain", None), ("drain", "vernon"), ("deep", "paris")):
        assert await try_it(service, zone) is ActionStatus.REJECTED
    assert calendar.events == {"one@x.com": []}
    assert await try_it("deep", "vernon") is ActionStatus.CONFIRMED


async def test_the_calendar_does_not_answer(session_factory, calendar) -> None:
    calendar.cannot_read = True
    result = await book(session_factory)
    assert result.status is ActionStatus.REJECTED
    assert "Nothing was booked" in result.reason


async def test_the_calendar_stops_after_the_first_check(
    session_factory, calendar
) -> None:
    """It answered the check, but not when we look again. Nothing was written yet."""
    answers = iter([False, True])
    real = calendar.find_busy

    async def find_busy(*details):
        calendar.cannot_read = next(answers)
        return await real(*details)

    calendar.find_busy = find_busy
    result = await book(session_factory)
    assert result.status is ActionStatus.FAILED
    assert "Nothing was booked" in result.reason


async def test_the_calendar_refuses(session_factory, calendar) -> None:
    calendar.problem = CalendarRefusedError()
    result = await book(session_factory)
    assert result.status is ActionStatus.FAILED
    assert "Nothing was booked" in result.reason


async def test_we_do_not_know_if_it_was_booked(session_factory, calendar) -> None:
    calendar.problem = CalendarUnavailableError()
    result = await book(session_factory, key="unclear")
    assert result.status is ActionStatus.OUTCOME_UNKNOWN
    async with session_factory() as session:
        assert await session.scalar(select(func.count(ExceptionCase.id))) == 1
    # Trying it again does not write anything.
    calendar.problem = None
    again = await book(session_factory, key="unclear")
    assert again.status is ActionStatus.OUTCOME_UNKNOWN
    assert calendar.events == {"one@x.com": []}
    # And the next customer does not have to wait for our lock.
    assert (await book(session_factory)).status is ActionStatus.CONFIRMED


async def test_waiting_too_long(session_factory, calendar, monkeypatch) -> None:
    from backend.operations.scheduling import visits

    def quick(sql: str):
        return text(sql.replace("10s", "50ms"))

    monkeypatch.setattr(visits, "text", quick)
    async with session_factory() as other:
        await other.execute(select(func.pg_advisory_xact_lock(BOOKING_LOCK)))
        result = await book(session_factory)
    assert result.status is ActionStatus.FAILED
    assert "Nothing was booked" in result.reason
    assert calendar.events == {"one@x.com": []}


async def test_without_the_owners_permission(session_factory, calendar) -> None:
    start = next_monday(10)
    # The company wants to know about a visit so early that only one or two hours are
    # left to decide.
    notice = int((start - datetime.now(VANCOUVER)).total_seconds() // 3600) - 1
    async with session_factory() as session:
        user = await session.scalar(select(User))
        await session.execute(text("DELETE FROM action_permissions"))
        settings = BookingSettings(**(vars(SETTINGS) | {"notice_hours": notice}))
        await choose_booking_settings(session, user, settings)
    result = await book(session_factory)
    assert result.status is ActionStatus.NEEDS_APPROVAL
    assert calendar.events == {"one@x.com": []}
    async with session_factory() as session:
        approval = await session.get(ApprovalRequest, result.action_id)
    assert approval.expires_at == start - timedelta(hours=notice)


@pytest.mark.parametrize("process", [api, voice])
async def test_each_process_can_book_from_the_start(
    process, test_database, session_factory, monkeypatch, tmp_path
) -> None:
    class Closable(MemoryCalendar):
        is_open = True

        async def close(self) -> None:
            self.is_open = False

    calendar, registered = Closable(), []
    key_file = tmp_path / "key.json"
    key_file.touch()
    monkeypatch.setenv("GOOGLE_CALENDAR_KEY", str(key_file))
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("VOICE_URL", "https://voice.example.com")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC" + "0" * 32)
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "test")
    # The voice process also adds this action. Remove it again after the test.
    monkeypatch.setitem(REGISTERED_ACTIONS, Action.TRANSFER_CALL, None)
    monkeypatch.setattr(process, "create_google_calendar", lambda _key: calendar)
    monkeypatch.setattr(process, "register_booking", registered.append)
    async with process.lifespan(FastAPI()):
        assert registered == [calendar]
        assert calendar.is_open
    assert registered == [calendar]
    assert not calendar.is_open
