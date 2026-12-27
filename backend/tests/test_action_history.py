"""Who can read the history, and what it shows."""

import pytest
from conftest import Login
from httpx2 import AsyncClient

from backend.business_setup.contract import AgentName
from backend.control.contract import ActionRequest, AgentActor, submit_action
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio


async def test_even_an_invented_action_is_in_the_history(
    login: Login, session_factory
) -> None:
    for number in range(3):
        request = ActionRequest(key=str(number), action="hack", input={"n": number})
        await submit_action(
            session_factory, AgentActor(AgentName.RECEPTIONIST), request
        )

    owner = await login("ana@example.com")
    newest = (await owner.get("/actions", params={"limit": 2})).json()
    assert [action["input"]["n"] for action in newest] == [2, 1]
    assert {a["agent"] for a in newest} == {"receptionist"}
    assert {a["status"] for a in newest} == {"rejected"}

    page = {"before": newest[-1]["created_at"]}
    older = (await owner.get("/actions", params=page)).json()
    assert [action["input"]["n"] for action in older] == [0]
    confirmed = await owner.get("/actions", params={"status": "confirmed"})
    assert confirmed.json() == []


async def test_who_may_read_the_history(login: Login, visitor: AsyncClient) -> None:
    operator = await login("bob@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert (await operator.get("/actions")).status_code == 200
    assert (await tom.get("/actions")).status_code == 403
    assert (await visitor.get("/actions")).status_code == 401
