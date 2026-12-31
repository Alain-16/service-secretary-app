"""The teams, and the connection with their Google calendars."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from conftest import Login
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc import jwt
from joserfc.jwk import RSAKey

from backend.entrypoints.api import app
from backend.integrations.google_calendar.calendar import (
    PERMISSIONS,
    GoogleCalendar,
    create_google_calendar,
)
from backend.operations.scheduling.ports import (
    BusyTime,
    CalendarAccess,
    CalendarEvent,
    CalendarRefusedError,
    CalendarUnavailableError,
)
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio

ADDRESS = "secretary@example.iam.gserviceaccount.com"
TEAM = {"name": " Team 1 ", "calendar_id": "Team1@group.calendar.google.com"}


class FakeCalendar:
    address = ADDRESS

    def __init__(self) -> None:
        self.access = CalendarAccess.WRITE
        self.fails = False
        self.asked: list[str] = []

    async def find_access(self, calendar_id: str) -> CalendarAccess:
        self.asked.append(calendar_id)
        if self.fails:
            raise CalendarUnavailableError
        return self.access

    async def close(self) -> None: ...


@pytest.fixture
def calendar(session_factory: object, monkeypatch: pytest.MonkeyPatch) -> FakeCalendar:
    fake = FakeCalendar()
    monkeypatch.setattr(app.state, "calendar", fake)
    return fake


async def test_add_and_remove_a_team(login: Login, calendar: FakeCalendar) -> None:
    ana = await login("ana@example.com")
    added = await ana.post("/teams", json=TEAM)
    assert added.status_code == 201
    assert added.json()["name"] == "Team 1"
    assert calendar.asked == ["team1@group.calendar.google.com"]
    assert (await ana.get("/teams")).json() == [added.json()]

    address = f"/teams/{added.json()['id']}"
    assert (await ana.delete(address)).status_code == 204
    assert (await ana.get("/teams")).json() == []
    assert (await ana.delete(address)).status_code == 404


@pytest.mark.parametrize(
    ("access", "words"), [("none", "cannot find"), ("read", "not write")]
)
async def test_a_calendar_that_we_cannot_use(
    login: Login, calendar: FakeCalendar, access: str, words: str
) -> None:
    calendar.access = CalendarAccess(access)
    ana = await login("ana@example.com")
    refused = await ana.post("/teams", json=TEAM)
    assert refused.status_code == 409
    # The owner must read what to do about it.
    assert words in refused.json()["detail"]
    assert ADDRESS in refused.json()["detail"]
    assert (await ana.get("/teams")).json() == []


async def test_google_does_not_answer(login: Login, calendar: FakeCalendar) -> None:
    calendar.fails = True
    ana = await login("ana@example.com")
    assert (await ana.post("/teams", json=TEAM)).status_code == 503
    assert (await ana.get("/teams")).json() == []


@pytest.mark.parametrize(
    "same", [{"name": "Team 1"}, {"calendar_id": "team1@group.calendar.google.com"}]
)
async def test_two_teams_never_share_a_name_or_calendar(
    login: Login, calendar: FakeCalendar, same: dict
) -> None:
    ana = await login("ana@example.com")
    await ana.post("/teams", json=TEAM)
    other = {"name": "Team 2", "calendar_id": "team2@group.calendar.google.com"}
    assert (await ana.post("/teams", json=other | same)).status_code == 409
    assert (await ana.post("/teams", json=other)).status_code == 201


@pytest.mark.parametrize(
    "wrong",
    [
        {"name": " "},
        # "primary" would be the calendar of our own Google address.
        {"calendar_id": "primary"},
        {"calendar_id": "https://calendar.google.com/calendar/embed?src=a@b.com"},
        {"color": "red"},
    ],
)
async def test_wrong_details(login: Login, calendar: FakeCalendar, wrong: dict) -> None:
    ana = await login("ana@example.com")
    assert (await ana.post("/teams", json=TEAM | wrong)).status_code == 422
    assert calendar.asked == []


async def test_only_owners_and_administrators(
    login: Login, visitor, calendar: FakeCalendar
) -> None:
    boss = await login("boss@example.com", Role.ADMINISTRATOR)
    team = (await boss.post("/teams", json=TEAM)).json()
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert (await tom.get("/teams")).status_code == 403
    assert (await tom.post("/teams", json=TEAM)).status_code == 403
    assert (await tom.delete(f"/teams/{team['id']}")).status_code == 403
    assert (await visitor.get("/teams")).status_code == 401


async def test_without_a_key_file(
    login: Login, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app.state, "calendar", None)
    ana = await login("ana@example.com")
    answer = await ana.post("/teams", json=TEAM)
    assert answer.status_code == 503
    assert "GOOGLE_CALENDAR_KEY" in answer.json()["detail"]
    assert (await ana.get("/teams")).json() == []


# --- The code for Google, with a pretend Google --------------------------------


class FakeGoogle:
    """Gives a login only for a request that is signed with the right key."""

    def __init__(self, key: rsa.RSAPrivateKey) -> None:
        self.key = RSAKey.import_key(key)
        self.logins = 0
        self.login_answer: httpx2.Response | None = None
        self.answer = httpx2.Response(200, json={"accessRole": "writer"})
        self.asked: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "oauth2.googleapis.com":
            self.logins += 1
            if self.login_answer is not None:
                return self.login_answer
            form = dict(httpx2.QueryParams(request.content.decode()))
            signed = jwt.decode(form["assertion"], self.key, algorithms=["RS256"])
            assert signed.header["kid"] == "key-1"
            assert signed.claims["iss"] == ADDRESS
            assert signed.claims["aud"] == "https://oauth2.googleapis.com/token"
            assert PERMISSIONS in (form.get("scope"), signed.claims.get("scope"))
            token = {"access_token": "secret", "expires_in": 3600}
            return httpx2.Response(200, json=token | {"token_type": "Bearer"})
        assert request.headers["authorization"] == "Bearer secret"
        self.asked.append(request)
        return self.answer


@pytest.fixture
def google_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def google(google_key: rsa.RSAPrivateKey) -> FakeGoogle:
    return FakeGoogle(google_key)


@pytest.fixture
def google_calendar(
    google: FakeGoogle, google_key: rsa.RSAPrivateKey, tmp_path: Path
) -> GoogleCalendar:
    file = tmp_path / "key.json"
    private_key = google_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    details = {
        "private_key_id": "key-1",
        "private_key": private_key,
        "client_email": ADDRESS,
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    file.write_text(json.dumps(details))
    calendar = create_google_calendar(file)
    calendar.client._transport = httpx2.MockTransport(google)
    calendar.client._mounts = {}
    return calendar


async def test_google_signs_us_in_once(
    google: FakeGoogle, google_calendar: GoogleCalendar
) -> None:
    assert google_calendar.address == ADDRESS
    for _ in range(2):
        access = await google_calendar.find_access("a#b@group.calendar.google.com")
        assert access is CalendarAccess.WRITE
    assert google.logins == 1
    assert google.asked[0].url.raw_path.startswith(
        b"/calendar/v3/calendars/a%23b%40group.calendar.google.com/events?"
    )


@pytest.mark.parametrize(
    ("role", "access"),
    [
        ("owner", "write"),
        ("writerWithoutPrivateAccess", "write"),
        ("reader", "read"),
        ("freeBusyReader", "read"),
        ("none", "none"),
        ("something new", "none"),
    ],
)
async def test_what_google_calls_it(
    google: FakeGoogle, google_calendar: GoogleCalendar, role: str, access: str
) -> None:
    google.answer = httpx2.Response(200, json={"accessRole": role})
    assert await google_calendar.find_access("a@b.com") == access


async def test_busy_times(
    google: FakeGoogle, google_calendar: GoogleCalendar, caplog
) -> None:
    google.answer = httpx2.Response(
        200,
        json={
            "calendars": {
                "a@b.com": {
                    "busy": [
                        {"start": "2027-01-11T17:00:00Z", "end": "2027-01-11T19:00:00Z"}
                    ]
                },
                "free@b.com": {"busy": []},
                "gone@b.com": {"errors": [{"reason": "notFound"}], "busy": []},
            }
        },
    )
    start, end = (datetime(2027, 1, 11, hour, tzinfo=UTC) for hour in (17, 19))
    asked = ["a@b.com", "free@b.com", "gone@b.com"]
    # "gone" must not look like a free calendar.
    assert await google_calendar.find_busy(asked, start, end) == {
        "a@b.com": [BusyTime(start, end)],
        "free@b.com": [],
    }
    assert "notFound" in caplog.text
    question = json.loads(google.asked[0].content)
    assert question["timeMin"] == "2027-01-11T17:00:00+00:00"
    assert [item["id"] for item in question["items"]] == asked


EVENT = CalendarEvent(
    id="0123456789abcdef",
    title="Drain cleaning: Kim",
    start=datetime(2027, 1, 11, 18, tzinfo=UTC),
    end=datetime(2027, 1, 11, 20, tzinfo=UTC),
    address="12 Lake Road",
    description="Phone: 250-555-0133",
)


async def test_add_an_event(
    google: FakeGoogle, google_calendar: GoogleCalendar
) -> None:
    await google_calendar.add_event("a@b.com", EVENT)
    [request] = google.asked
    assert request.method == "POST"
    assert json.loads(request.content) == {
        "id": "0123456789abcdef",
        "summary": "Drain cleaning: Kim",
        "location": "12 Lake Road",
        "description": "Phone: 250-555-0133",
        "start": {"dateTime": "2027-01-11T18:00:00+00:00"},
        "end": {"dateTime": "2027-01-11T20:00:00+00:00"},
    }


@pytest.mark.parametrize("code", [400, 403, 404])
async def test_google_refuses_an_event(
    google: FakeGoogle, google_calendar: GoogleCalendar, code: int
) -> None:
    google.answer = httpx2.Response(code, text="no")
    with pytest.raises(CalendarRefusedError):
        await google_calendar.add_event("a@b.com", EVENT)


async def test_the_event_exists_already(
    google: FakeGoogle, google_calendar: GoogleCalendar
) -> None:
    google.answer = httpx2.Response(409, text="duplicate")
    await google_calendar.add_event("a@b.com", EVENT)
    assert len(google.asked) == 1


@pytest.mark.parametrize("first", ["timeout", "error 500"])
@pytest.mark.parametrize(
    ("second", "is_there"),
    [
        (httpx2.Response(200, json={"status": "confirmed"}), True),
        (httpx2.Response(200, json={"status": "cancelled"}), False),
        (httpx2.Response(404), False),
        (httpx2.Response(500), False),
    ],
)
async def test_no_clear_answer(
    google_calendar: GoogleCalendar, first: str, second: httpx2.Response, is_there: bool
) -> None:
    """We look for the event, and never write it a second time."""
    asked = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "oauth2.googleapis.com":
            token = {"access_token": "secret", "expires_in": 3600}
            return httpx2.Response(200, json=token | {"token_type": "Bearer"})
        asked.append(f"{request.method} {request.url.path.split('/')[-1]}")
        if request.method == "GET":
            return second
        if first == "timeout":
            raise httpx2.ReadTimeout("too slow")
        return httpx2.Response(500)

    google_calendar.client._transport = httpx2.MockTransport(answer)
    if is_there:
        await google_calendar.add_event("a@b.com", EVENT)
    else:
        with pytest.raises(CalendarUnavailableError):
            await google_calendar.add_event("a@b.com", EVENT)
    assert asked == ["POST events", "GET 0123456789abcdef"]


@pytest.mark.parametrize(
    ("answer", "is_there"),
    [
        (httpx2.Response(404), False),
        (httpx2.Response(410), False),
        (httpx2.Response(200, json={"status": "cancelled"}), False),
        (
            httpx2.Response(
                200,
                json={
                    "status": "confirmed",
                    "start": {"date": "2027-01-11"},
                    "end": {"date": "2027-01-12"},
                },
            ),
            False,
        ),
        (
            httpx2.Response(
                200,
                json={
                    "status": "confirmed",
                    "start": {"dateTime": "2027-01-11T10:00:00-08:00"},
                    "end": {"dateTime": "2027-01-11T12:00:00-08:00"},
                },
            ),
            True,
        ),
    ],
)
async def test_find_an_event(
    google: FakeGoogle,
    google_calendar: GoogleCalendar,
    answer: httpx2.Response,
    is_there: bool,
) -> None:
    google.answer = answer
    found = await google_calendar.find_event("a@b.com", EVENT.id)
    assert google.asked[0].url.path.endswith(f"/events/{EVENT.id}")
    assert found == (BusyTime(EVENT.start, EVENT.end) if is_there else None)


@pytest.mark.parametrize(
    ("first", "second", "result"),
    [
        (204, None, None),
        (404, None, None),
        (410, None, None),
        (403, None, CalendarRefusedError),
        (500, 404, None),  # Google did it, but the answer was wrong
        (500, 200, CalendarUnavailableError),
        ("timeout", 410, None),
        ("timeout", "timeout", CalendarUnavailableError),
    ],
)
async def test_remove_an_event(
    google_calendar: GoogleCalendar, first: object, second: object, result: type | None
) -> None:
    asked = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "oauth2.googleapis.com":
            token = {"access_token": "secret", "expires_in": 3600}
            return httpx2.Response(200, json=token | {"token_type": "Bearer"})
        asked.append(request.method)
        code = first if request.method == "DELETE" else second
        if code == "timeout":
            raise httpx2.ReadTimeout("too slow")
        return httpx2.Response(code, json={"status": "confirmed"})

    google_calendar.client._transport = httpx2.MockTransport(answer)
    if result is None:
        await google_calendar.remove_event("a@b.com", EVENT.id)
    else:
        with pytest.raises(result):
            await google_calendar.remove_event("a@b.com", EVENT.id)
    assert asked == ["DELETE"] + ["GET"] * (second is not None)


async def test_a_calendar_that_nobody_shared(
    google: FakeGoogle, google_calendar: GoogleCalendar
) -> None:
    google.answer = httpx2.Response(404, json={"error": {"code": 404}})
    assert await google_calendar.find_access("a@b.com") is CalendarAccess.NONE


async def test_google_refuses(
    google: FakeGoogle,
    google_calendar: GoogleCalendar,
    caplog: pytest.LogCaptureFixture,
) -> None:
    google.answer = httpx2.Response(403, text="Calendar API has not been used")
    with pytest.raises(CalendarUnavailableError):
        await google_calendar.find_access("a@b.com")
    assert "Calendar API has not been used" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(400, json={"error": "invalid_grant"}),
        httpx2.Response(500, text="oops"),
        httpx2.Response(200, text="not JSON"),
    ],
)
async def test_google_does_not_accept_our_key(
    google: FakeGoogle, google_calendar: GoogleCalendar, answer: httpx2.Response
) -> None:
    google.login_answer = answer
    with pytest.raises(CalendarUnavailableError):
        await google_calendar.find_access("a@b.com")


async def test_no_internet(google_calendar: GoogleCalendar) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("too slow")

    google_calendar.client._transport = httpx2.MockTransport(fail)
    with pytest.raises(CalendarUnavailableError):
        await google_calendar.find_access("a@b.com")
