"""Which times we offer, and how the owner chooses the length of a visit."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import Login
from sqlalchemy import select

from backend.business_setup.contract import Rulebook
from backend.business_setup.versions import publish, save_draft
from backend.entrypoints.api import app
from backend.operations.scheduling.booking_settings import (
    BookingSettings,
    choose_booking_settings,
)
from backend.operations.scheduling.free_times import find_free_windows, list_windows
from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import BusyTime, CalendarUnavailableError
from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role, User

pytestmark = pytest.mark.anyio

VANCOUVER = ZoneInfo("America/Vancouver")
MONDAY = date(2027, 1, 11)
SUNDAY_NOON = datetime(2027, 1, 10, 12, tzinfo=VANCOUVER)
SETTINGS = BookingSettings(
    visit_minutes=120,
    service_minutes={"deep": 240},
    window_minutes=120,
    notice_hours=0,
    days_ahead=30,
)


def write_rules(**changes) -> Rulebook:
    open_day = [{"opens": "08:00", "closes": "17:00"}]
    details = {
        "profile": {"timezone": "America/Vancouver"},
        "locations": [
            {
                "id": "office",
                "city": "Kelowna",
                "hours": {"monday": open_day, "tuesday": open_day, "sunday": []},
            }
        ],
        "services": [
            {"id": "drain", "name": "Drain cleaning", "offered": True},
            {"id": "deep", "name": "Deep cleaning", "offered": True},
            {"id": "roof", "name": "Roof repair", "offered": False},
        ],
    }
    return Rulebook.model_validate(details | changes)


def show(windows: Sequence) -> list[str]:
    return [f"{one.start:%a %H:%M}-{one.end:%H:%M}" for one in windows]


def list_for(rules: Rulebook, now=SUNDAY_NOON, days=1, service="drain", **changes):
    settings = BookingSettings(**(vars(SETTINGS) | changes))
    last_day = MONDAY + timedelta(days=days - 1)
    return list_windows(rules, settings, service, MONDAY, last_day, now)


# --- The windows of a day ------------------------------------------------------


def test_a_normal_day() -> None:
    windows = list_for(write_rules())
    # 16 to 18 does not fit, because they close at 17.
    assert show(windows) == [
        "Mon 08:00-10:00",
        "Mon 10:00-12:00",
        "Mon 12:00-14:00",
        "Mon 14:00-16:00",
    ]
    assert windows[0].visit_ends == datetime(2027, 1, 11, 10, tzinfo=VANCOUVER)


def test_a_long_visit_ends_before_closing() -> None:
    windows = list_for(write_rules(), service="deep")
    assert show(windows)[-1] == "Mon 12:00-14:00"
    assert windows[-1].visit_ends.hour == 16


def test_a_short_visit_still_needs_the_whole_window() -> None:
    assert show(list_for(write_rules(), visit_minutes=30))[-1] == "Mon 14:00-16:00"


def test_closed_days_and_unknown_hours() -> None:
    # Wednesday has no hours in the rulebook. We do not guess them.
    assert {text[:3] for text in show(list_for(write_rules(), days=7))} == {
        "Mon",
        "Tue",
    }
    rules = write_rules()
    rules.locations[0].closed_dates = [MONDAY]
    assert list_for(rules) == []
    assert list_for(write_rules(profile={})) == []


def test_not_too_soon() -> None:
    now = datetime(2027, 1, 11, 8, 1, tzinfo=VANCOUVER)
    assert show(list_for(write_rules(), now=now))[0] == "Mon 10:00-12:00"
    late = list_for(write_rules(), now=now, notice_hours=24, days=2)
    assert show(late)[0] == "Tue 10:00-12:00"


def test_not_too_far_and_never_in_the_past() -> None:
    assert list_for(write_rules(), days=2, days_ahead=1)[-1].start.date() == MONDAY
    tuesday = datetime(2027, 1, 12, 7, tzinfo=VANCOUVER)
    assert {text[:3] for text in show(list_for(write_rules(), tuesday, days=2))} == {
        "Tue"
    }


def test_two_locations_with_the_same_hours() -> None:
    rules = write_rules()
    second = rules.locations[0].model_copy(update={"id": "second"})
    rules.locations.append(second)
    assert len(list_for(rules)) == 4


def test_the_night_when_the_clocks_change() -> None:
    """On 14 March 2027, the clock in Vancouver jumps from 2:00 to 3:00."""
    all_day = {"sunday": [{"opens": "00:00", "closes": "00:00"}]}
    rules = write_rules(
        locations=[{"id": "office", "city": "Kelowna", "hours": all_day}]
    )
    day = date(2027, 3, 14)
    now = datetime(2027, 3, 13, 12, tzinfo=VANCOUVER)
    windows = list_windows(rules, SETTINGS, "drain", day, day, now)
    assert show(windows)[:2] == ["Sun 00:00-03:00", "Sun 03:00-05:00"]
    assert len(windows) == 11  # this day has only 23 hours
    for window in windows:
        length = window.end.astimezone(UTC) - window.start.astimezone(UTC)
        assert length == timedelta(hours=2)


# --- With the calendars of the teams ------------------------------------------


class BusyCalendar:
    address = "secretary@example.com"

    def __init__(self) -> None:
        self.busy: dict[str, list[BusyTime]] = {"one@x.com": [], "two@x.com": []}
        self.asked = 0

    async def find_busy(self, calendar_ids, start, end) -> dict[str, list[BusyTime]]:
        self.asked += 1
        assert start < end
        return {name: self.busy[name] for name in calendar_ids if name in self.busy}


def busy(start: int, end: int) -> BusyTime:
    return BusyTime(
        *(datetime(2027, 1, 11, hour, tzinfo=VANCOUVER) for hour in (start, end))
    )


@pytest.fixture
def calendar(session_factory, monkeypatch) -> BusyCalendar:
    fake = BusyCalendar()
    monkeypatch.setattr(app.state, "calendar", fake)
    return fake


@pytest.fixture
async def ana(login: Login, session_factory, calendar):
    """An owner with rules, two teams and booking settings."""
    browser = await login("ana@example.com")
    async with session_factory() as session:
        user = await session.scalar(select(User))
        draft = await save_draft(session, user, write_rules(), [], [], None)
        await publish(session, user, draft)
        for name in ("one", "two"):
            session.add(Team(name=name, calendar_id=f"{name}@x.com", added_by=user.id))
        await choose_booking_settings(session, user, SETTINGS)
    return browser


async def find(session_factory, calendar, service="drain", day=MONDAY) -> dict:
    """Return for each window the names of the free teams."""
    async with session_factory() as session:
        names = {team.id: team.name for team in await session.scalars(select(Team))}
        windows = await find_free_windows(
            session, calendar, service, day, day, SUNDAY_NOON
        )
    return {
        one.start.hour: [names[team_id] for team_id in one.free_team_ids]
        for one in windows
    }


async def test_only_free_teams(ana, session_factory, calendar) -> None:
    calendar.busy = {
        "one@x.com": [busy(8, 10), busy(13, 14)],
        "two@x.com": [busy(8, 9), busy(9, 12)],
    }
    assert await find(session_factory, calendar) == {
        10: ["one"],  # the visit of 8 to 10 just ended
        12: ["two"],
        14: ["one", "two"],
    }
    # Four hours, so one team is not free at 10, and neither at 12.
    assert await find(session_factory, calendar, "deep") == {12: ["two"]}


async def test_a_calendar_that_does_not_answer_is_not_free(
    ana, session_factory, calendar, caplog
) -> None:
    del calendar.busy["one@x.com"]
    assert set(map(tuple, (await find(session_factory, calendar)).values())) == {
        ("two",)
    }
    async with session_factory() as session:
        one = await session.scalar(select(Team).where(Team.name == "one"))
    # The log must say which team it is, and only that one.
    assert caplog.text.count("We cannot read the calendar") == 1
    assert str(one.id) in caplog.text
    calendar.busy = {}
    with pytest.raises(CalendarUnavailableError):
        await find(session_factory, calendar)


async def test_a_closed_day_needs_no_calendar(ana, session_factory, calendar) -> None:
    sunday = MONDAY + timedelta(days=6)
    assert await find(session_factory, calendar, day=sunday) == {}
    assert calendar.asked == 0


async def test_what_is_missing(login: Login, session_factory, calendar) -> None:
    async def problem(service: str = "drain") -> str:
        with pytest.raises(ConflictError) as error:
            await find(session_factory, calendar, service)
        return str(error.value)

    await login("ana@example.com")
    assert "timezone" in await problem()
    async with session_factory() as session:
        user = await session.scalar(select(User))
        draft = await save_draft(session, user, write_rules(), [], [], None)
        await publish(session, user, draft)
    assert "does not offer roof" in await problem("roof")
    assert "does not offer pizza" in await problem("pizza")
    assert "how long" in await problem()
    async with session_factory() as session:
        await choose_booking_settings(session, user, SETTINGS)
    assert "no team" in await problem()
    assert calendar.asked == 0


# --- The addresses --------------------------------------------------------------


async def test_the_owner_chooses(ana) -> None:
    chosen = {"visit_minutes": 90, "service_minutes": {"drain": 60}}
    answer = await ana.put("/booking-settings", json=chosen)
    others = {"window_minutes": 120, "notice_hours": 24, "days_ahead": 30}
    assert answer.json() == chosen | others
    assert (await ana.get("/booking-settings")).json() == chosen | others


async def test_nothing_chosen_yet(login: Login) -> None:
    ana = await login("ana@example.com")
    assert (await ana.get("/booking-settings")).json() is None


@pytest.mark.parametrize(
    ("wrong", "status"),
    [
        ({}, 422),
        ({"visit_minutes": 5}, 422),
        ({"visit_minutes": 60, "service_minutes": {"drain": 0}}, 422),
        ({"visit_minutes": 60, "service_minutes": {"dran": 60}}, 409),
        ({"visit_minutes": 60, "days_ahead": 365}, 422),
        ({"visit_minutes": 60, "travel": 10}, 422),
    ],
)
async def test_wrong_settings(ana, wrong: dict, status: int) -> None:
    assert (await ana.put("/booking-settings", json=wrong)).status_code == status
    assert (await ana.get("/booking-settings")).json()["visit_minutes"] == 120


async def test_look_up_free_times(ana) -> None:
    today = datetime.now(VANCOUVER).date()
    days = {"first_day": str(today), "last_day": str(today + timedelta(days=14))}
    found = await ana.get("/free-times", params=days | {"service_id": "drain"})
    assert found.status_code == 200
    assert len(found.json()) >= 8
    assert len(found.json()[0]["free_team_ids"]) == 2
    refused = await ana.get("/free-times", params=days | {"service_id": "roof"})
    assert refused.status_code == 409


async def test_only_owners_and_administrators(login: Login, ana, visitor) -> None:
    tom = await login("tom@example.com", Role.TECHNICIAN)
    for address in ("/booking-settings", "/free-times"):
        assert (await tom.get(address)).status_code == 403
        assert (await visitor.get(address)).status_code == 401
    changed = await tom.put("/booking-settings", json={"visit_minutes": 60})
    assert changed.status_code == 403
