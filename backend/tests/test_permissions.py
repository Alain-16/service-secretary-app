"""What the owner lets the agents do by themselves."""

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from conftest import Login
from httpx2 import AsyncClient, Response
from sqlalchemy.exc import IntegrityError

from backend.business_setup.actions import (
    CRITICAL_ACTIONS,
    GRANTABLE_ACTIONS,
    Action,
    AgentName,
)
from backend.business_setup.contract import find_permission
from backend.business_setup.models import ActionPermission
from backend.business_setup.permissions import wait_for_other_changes
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio

BOOK = Action.RESERVE_APPOINTMENT
RECEPTIONIST, HELPER = AgentName.RECEPTIONIST, AgentName.OPERATIONS_TOOL

Level = Callable[..., Awaitable[str]]


@pytest.fixture
def level(session_factory) -> Level:
    """What the gateway will ask before each action."""

    async def ask(agent: AgentName, action: Action = BOOK) -> str:
        async with session_factory() as session:
            return (await find_permission(session, action, agent)).level.value

    return ask


async def allow(
    browser: AsyncClient, agent: str | None, action: str = BOOK
) -> Response:
    return await browser.post("/permissions", json={"action": action, "agent": agent})


async def take_back(browser: AsyncClient, permission_id: str) -> int:
    return (await browser.delete(f"/permissions/{permission_id}")).status_code


def test_every_action_is_either_grantable_or_critical() -> None:
    assert GRANTABLE_ACTIONS.keys() | CRITICAL_ACTIONS.keys() == set(Action)
    assert not GRANTABLE_ACTIONS.keys() & CRITICAL_ACTIONS.keys()


async def test_agents_ask_first_until_the_owner_allows_it(
    login: Login, level: Level
) -> None:
    owner = await login("ana@example.com")
    assert await level(RECEPTIONIST) == "ask_first"

    permission = (await allow(owner, RECEPTIONIST)).json()
    assert await level(RECEPTIONIST) == "granted"
    assert await level(HELPER) == "ask_first"
    assert await level(RECEPTIONIST, Action.CANCEL_APPOINTMENT) == "ask_first"

    assert await take_back(owner, permission["id"]) == 204
    assert await level(RECEPTIONIST) == "ask_first"


@pytest.mark.parametrize("action", CRITICAL_ACTIONS)
async def test_critical_actions_can_never_be_granted(
    login: Login, level: Level, session_factory, action: Action
) -> None:
    owner = await login("ana@example.com")
    assert (await allow(owner, None, action)).status_code == 409

    # Not even by someone who writes in the database directly.
    owner_id = (await owner.get("/auth/me")).json()["id"]
    async with session_factory() as session:
        session.add(ActionPermission(action=action, granted_by=owner_id))
        await session.commit()
    assert await level(RECEPTIONIST, action) == "critical"


async def test_taking_back_from_everyone_leaves_nobody(
    login: Login, level: Level
) -> None:
    owner = await login("ana@example.com")
    single = (await allow(owner, RECEPTIONIST)).json()
    everyone = (await allow(owner, None)).json()
    assert await level(HELPER) == "granted"

    # The old permission was replaced. "Done" would be a false answer here,
    # because the receptionist may still book.
    assert await take_back(owner, single["id"]) == 409
    assert (await allow(owner, HELPER)).status_code == 409

    assert await take_back(owner, everyone["id"]) == 204
    assert await level(RECEPTIONIST) == await level(HELPER) == "ask_first"


async def test_who_may_decide(login: Login, visitor: AsyncClient, level: Level) -> None:
    owner = await login("ana@example.com")
    operator = await login("bob@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)

    assert (await allow(operator, RECEPTIONIST)).status_code == 403
    assert (await allow(tom, RECEPTIONIST)).status_code == 403
    assert (await allow(visitor, RECEPTIONIST)).status_code == 401
    assert await level(RECEPTIONIST) == "ask_first"

    permission_id = (await allow(owner, RECEPTIONIST)).json()["id"]
    assert await take_back(operator, permission_id) == 403
    assert (await operator.get("/permissions")).status_code == 200
    assert (await tom.get("/permissions")).status_code == 403


@pytest.mark.parametrize(
    "details",
    [
        {"action": "reserve_appointment"},  # which agent?
        {"action": "reserve_appointment", "agent": "receptionnist"},
        {"action": "do_anything", "agent": None},
    ],
)
async def test_unclear_requests_are_refused(
    login: Login, details: dict[str, str | None]
) -> None:
    owner = await login("ana@example.com")
    assert (await owner.post("/permissions", json=details)).status_code == 422


async def test_the_owner_sees_what_is_allowed_and_the_history(login: Login) -> None:
    owner = await login("ana@example.com")
    first = (await allow(owner, RECEPTIONIST)).json()
    await take_back(owner, first["id"])
    second = (await allow(owner, RECEPTIONIST)).json()

    actions = {a["action"]: a for a in (await owner.get("/permissions")).json()}
    assert set(actions) == set(Action)
    assert [p["id"] for p in actions[BOOK]["permissions"]] == [second["id"]]
    assert actions["issue_refund"]["is_critical"]

    history = (await owner.get("/permissions/history")).json()
    assert [(p["id"], p["revoked_at"] is None) for p in history] == [
        (second["id"], True),
        (first["id"], False),
    ]


async def test_two_owners_deciding_at_once(
    login: Login, level: Level, session_factory
) -> None:
    ana, bob = await login("ana@example.com"), await login("bob@example.com")
    async with session_factory() as session:
        # Hold the lock, so that both really wait at the same moment.
        await wait_for_other_changes(session)
        deciding = [
            asyncio.create_task(allow(ana, None)),
            asyncio.create_task(allow(bob, None)),
        ]
        await asyncio.sleep(0.3)
        assert not any(task.done() for task in deciding)
        # Agents do not have to wait to learn what they may do.
        assert await asyncio.wait_for(level(RECEPTIONIST), timeout=2) == "ask_first"
        await session.rollback()

    answers = await asyncio.gather(*deciding)
    assert sorted(answer.status_code for answer in answers) == [201, 409]


async def test_the_database_refuses_the_same_permission_twice(
    login: Login, session_factory
) -> None:
    owner = await login("ana@example.com")
    owner_id = (await owner.get("/auth/me")).json()["id"]
    async with session_factory() as session:
        for _ in range(2):
            session.add(ActionPermission(action=BOOK, granted_by=owner_id))
        with pytest.raises(IntegrityError):
            await session.commit()
