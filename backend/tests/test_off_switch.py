"""The off switch: who may use it, and what the gateway does."""

import asyncio

import pytest
from conftest import Login
from httpx2 import AsyncClient
from sqlalchemy import func, select
from test_approvals import REFUND, ana, choose, id_of  # noqa: F401
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    count_visits,
    owner,
    register,
    submit,
)

from backend.business_setup.contract import AgentName
from backend.control.contract import StaffActor
from backend.control.models import AgentStop
from backend.platform.identity.models import Role, User

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

ALL = {"agent": None, "note": "Something is wrong"}
RECEPTIONIST = {"agent": "receptionist", "note": "It gave wrong prices"}


async def test_the_overview_shows_what_really_runs(ana: AsyncClient) -> None:
    before = (await ana.get("/agents")).json()
    assert (len(before["running"]), before["stops"]) == (len(AgentName), [])

    one = (await ana.post("/agents/stop", json=RECEPTIONIST)).json()
    assert len(one["running"]) == len(AgentName) - 1
    assert "receptionist" not in one["running"]
    [stop] = one["stops"]
    assert (stop["note"], stop["stopped_by"]) == (
        RECEPTIONIST["note"],
        await id_of(ana),
    )

    everyone = (await ana.post("/agents/stop", json=ALL)).json()
    assert everyone["running"] == []
    # The receptionist was stopped separately, so it stays stopped.
    after = (await ana.post("/agents/restart", json={"agent": None})).json()
    assert len(after["running"]) == len(AgentName) - 1
    assert [stop["agent"] for stop in after["stops"]] == ["receptionist"]


async def test_five_people_stopping_at_once(ana: AsyncClient, session_factory) -> None:
    answers = await asyncio.gather(
        *(ana.post("/agents/stop", json=ALL) for _ in range(5))
    )
    assert {answer.status_code for answer in answers} == {200}
    async with session_factory() as session:
        count = select(func.count()).select_from(AgentStop)
        assert await session.scalar(count) == 1

    assert (await ana.post("/agents/restart", json={"agent": None})).is_success
    again = await ana.post("/agents/restart", json={"agent": None})
    assert again.status_code == 409


async def test_who_may_stop_and_restart(
    ana: AsyncClient, login: Login, visitor: AsyncClient
) -> None:
    carol = await login("carol@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert (await tom.get("/agents")).status_code == 403
    assert (await tom.post("/agents/stop", json=ALL)).status_code == 403

    # Every administrator may stop. Restarting needs more trust.
    assert (await carol.post("/agents/stop", json=ALL)).status_code == 200
    restart = {"agent": None}
    assert (await carol.post("/agents/restart", json=restart)).status_code == 403
    await choose(ana, await id_of(carol))
    assert (await carol.post("/agents/restart", json=restart)).status_code == 200


@pytest.mark.parametrize("details", [{"note": "x"}, {"agent": None, "note": " "}])
async def test_stopping_needs_an_agent_and_a_note(
    ana: AsyncClient, details: dict
) -> None:
    assert (await ana.post("/agents/stop", json=details)).status_code == 422
    assert (await ana.get("/agents")).json()["stops"] == []


async def test_the_gateway_refuses_a_stopped_agent(
    ana: AsyncClient, owner: User, submit: Submit, count_visits
) -> None:
    waiting = await submit(**REFUND)
    await ana.post("/agents/stop", json=RECEPTIONIST)

    # Even an action that the owner allowed.
    result = await submit()
    assert (result.status, result.reason) == (
        "rejected",
        "This agent is switched off.",
    )
    assert await count_visits() == 0
    # People can still work, and still decide about what was already asked.
    dispatcher = StaffActor(owner.id, Role.DISPATCHER)
    assert (await submit(dispatcher)).status == "confirmed"
    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "confirmed"
