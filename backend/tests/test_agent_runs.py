"""Every run is saved, its cost counts, and a failure reaches a person."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import Login
from httpx2 import AsyncClient
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sorter import SORTER, PriceQuestion
from sqlalchemy import select, update
from test_approvals import REFUND, ana, id_of  # noqa: F401
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    owner,
    register,
    submit,
)
from test_limits import ASK_PRICE, FINISH, broken_model, model_that

from backend.assistant.harness.definition import AgentLimits, AgentTool, ToolContext
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.runners import text
from backend.assistant.harness.runners.text import run_agent
from backend.business_setup.contract import AgentName
from backend.control.contract import FailureKind, RunDetails, finish_run, start_run
from backend.control.exceptions.finding import find_new_problems
from backend.control.models import AgentRun, RunStatus
from backend.platform.identity.models import Role
from backend.platform.logs import correlation_id

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

SECRET = "Maria Lopez lives at 12 Pine Street"
DONE = {"resolution": "resolved", "note": "It works again"}

Run = Callable[..., Awaitable[str | None]]


@pytest.fixture
def run(session_factory) -> Run:
    """Run the agent. Return why it failed, or None if it did not."""

    async def run_sorter(model: Model, tool=None, **limits: Any) -> str | None:
        definition = replace(SORTER, limits=AgentLimits(**limits))
        if tool is not None:
            price = AgentTool("look_up_price", "Find a price", PriceQuestion, tool)
            definition = replace(definition, tools=(price,))
        context = ToolContext(definition.name, session_factory)
        try:
            await run_agent(definition, model, context, SECRET)
        except AgentFailedError as error:
            return error.kind
        return None

    return run_sorter


@pytest.fixture
def read_runs(session_factory) -> Callable[[], Awaitable[list[AgentRun]]]:
    async def read() -> list[AgentRun]:
        async with session_factory() as session:
            query = select(AgentRun).order_by(AgentRun.started_at)
            return list(await session.scalars(query))

    return read


async def start(session_factory, dollars: str = "0.10") -> UUID:
    return await start_run(
        session_factory,
        AgentName.RECEPTIONIST,
        "1",
        120,
        Decimal(dollars),
        str(uuid4()),
    )


async def change_run(session_factory, run_id: UUID, **values: Any) -> None:
    async with session_factory() as session:
        await session.execute(
            update(AgentRun).where(AgentRun.id == run_id).values(**values)
        )
        await session.commit()


async def open_cases(browser: AsyncClient) -> list[dict[str, Any]]:
    return (await browser.get("/exceptions")).json()


# --- What is saved ------------------------------------------------------------


async def test_a_run_is_saved_without_private_details(run: Run, read_runs) -> None:
    call = ToolCallPart("look_up_price", {"service": SECRET})
    correlation_id.set(None)
    assert await run(model_that(call, ASK_PRICE, FINISH, tokens=10_000)) is None

    [saved] = await read_runs()
    assert (saved.agent, saved.version, saved.status) == (
        "receptionist",
        "1",
        "finished",
    )
    assert (saved.steps, saved.input_tokens) == (3, 30_000)
    assert Decimal("0.06") <= saved.dollars < Decimal("0.07")
    assert saved.models == ["gpt-6.2-sol"]
    assert saved.correlation_id == correlation_id.get()
    assert [(c["tool"], c["outcome"]) for c in saved.tool_calls] == [
        ("look_up_price", "refused"),
        ("look_up_price", "done"),
    ]
    everything = str({c.name: getattr(saved, c.name) for c in AgentRun.__table__.c})
    assert "Maria" not in everything


async def test_the_record_shows_that_the_backup_answered(run: Run, read_runs) -> None:
    backup = model_that(FINISH, name="gpt-6.1-terra")
    assert await run(FallbackModel(broken_model(), backup)) is None
    [saved] = await read_runs()
    assert saved.models == ["gpt-6.1-terra"]


async def test_a_failed_run_has_a_cost_too(run: Run, read_runs) -> None:
    stuck = model_that(ASK_PRICE, tokens=10_000)
    assert await run(stuck, max_steps=2) == "limit_reached"
    assert await run(broken_model()) == "model_unavailable"
    expensive, free = await read_runs()
    assert (expensive.status, expensive.failure) == ("failed", "limit_reached")
    assert (expensive.steps, expensive.dollars) == (2, Decimal("0.04"))
    assert (free.steps, free.dollars) == (0, 0)


async def test_a_tool_that_breaks_or_is_too_slow(run: Run, read_runs) -> None:
    async def crash(context: ToolContext, question: PriceQuestion) -> str:
        raise RuntimeError("The price list is broken")

    async def search(context: ToolContext, question: PriceQuestion) -> str:
        await asyncio.sleep(30)
        return "150 dollars"

    assert await run(model_that(ASK_PRICE), crash) == "broken"
    assert await run(model_that(ASK_PRICE), search, max_seconds=0.3) == "limit_reached"
    for saved in await read_runs():
        [call] = saved.tool_calls
        assert call["outcome"] == "failed"
        assert call["seconds"] < 5


async def test_an_unknown_price_counts_as_the_highest(run: Run, read_runs) -> None:
    new_model = model_that(ASK_PRICE, name="a-very-new-model")
    await run(new_model, max_dollars=Decimal("0.25"))
    [saved] = await read_runs()
    assert saved.dollars == Decimal("0.25")


async def test_a_bad_answer_is_not_in_the_logs(run: Run, caplog) -> None:
    nonsense = model_that(ToolCallPart("final_result", {"price": {"x": SECRET}}))
    assert await run(nonsense) == "bad_answer"
    assert "bad_answer" in caplog.text
    assert "Maria" not in caplog.text


async def test_when_the_record_cannot_be_saved(run: Run, monkeypatch) -> None:
    async def fail(*details: Any, **more: Any) -> None:
        raise RuntimeError("The database does not answer")

    # The work is done, so the caller gets the answer. The timer closes the run.
    monkeypatch.setattr(text, "finish_run", fail)
    assert await run(model_that(FINISH)) is None

    # But an agent never works without a record.
    asked = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        asked.append(messages)
        return ModelResponse(parts=[FINISH])

    monkeypatch.setattr(text, "start_run", fail)
    assert await run(FunctionModel(answer, model_name="gpt-6.2-sol")) == "broken"
    assert asked == []


# --- A failure reaches a person -----------------------------------------------


async def test_the_same_problem_is_one_exception(ana: AsyncClient, run: Run) -> None:
    await asyncio.gather(*(run(broken_model()) for _ in range(5)))
    [case] = await open_cases(ana)
    assert (case["kind"], case["agent"], case["failure"]) == (
        "agent_failed",
        "receptionist",
        "model_unavailable",
    )
    assert (case["failed_runs"], case["action"]) == (5, None)
    assert case["last_failed_at"] is not None
    assert "did not answer" in case["explanation"]
    assert case["responsible_id"] == await id_of(ana)

    # Another problem is another exception.
    await run(model_that(ASK_PRICE), max_steps=1)
    assert len(await open_cases(ana)) == 2
    runs = (await ana.get("/agents/runs", params={"case_id": case["id"]})).json()
    assert len(runs) == 5


async def test_after_closing_a_new_failure_opens_a_new_case(
    ana: AsyncClient, run: Run
) -> None:
    await run(broken_model())
    [first] = await open_cases(ana)
    address = f"/exceptions/{first['id']}/close"
    wrong = await ana.post(address, json=DONE | {"action_was_done": True})
    assert wrong.status_code == 409
    assert (await ana.post(address, json=DONE)).status_code == 204
    [closed] = (await ana.get("/exceptions/closed")).json()
    assert (closed["agent"], closed["failure"]) == ("receptionist", "model_unavailable")

    await run(broken_model())
    [second] = await open_cases(ana)
    assert (second["id"] != first["id"], second["failed_runs"]) == (True, 1)


async def test_work_for_a_stopped_agent_reaches_a_person(
    ana: AsyncClient, run: Run
) -> None:
    stop = {"agent": "receptionist", "note": "It gave wrong prices"}
    await ana.post("/agents/stop", json=stop)
    assert await run(model_that(FINISH)) == "switched_off"
    [case] = await open_cases(ana)
    assert case["failure"] == "switched_off"


async def test_a_run_that_was_interrupted(
    ana: AsyncClient, session_factory, read_runs
) -> None:
    lost, busy = await start(session_factory), await start(session_factory)
    past = datetime.now(UTC) - timedelta(seconds=1)
    await change_run(session_factory, lost, must_end_by=past)

    async def look() -> None:
        async with session_factory() as session:
            await find_new_problems(session)

    # The timer and two open screens may look at the same moment.
    await asyncio.gather(look(), look(), look())
    [case] = await open_cases(ana)
    assert (case["failure"], case["failed_runs"]) == ("interrupted", 1)
    # We do not know what it used, so the highest cost still counts.
    status = {r.id: (r.status, r.dollars) for r in await read_runs()}
    assert status == {
        lost: (RunStatus.FAILED, Decimal("0.10")),
        busy: (RunStatus.RUNNING, Decimal("0.10")),
    }

    # If it ends after all, the record does not change any more.
    await finish_run(session_factory, lost, RunDetails(), None)
    assert (await read_runs())[0].failure is FailureKind.INTERRUPTED


async def test_the_timer_leaves_a_run_that_is_ending_now(
    ana: AsyncClient, session_factory, read_runs
) -> None:
    ending = await start(session_factory)
    past = datetime.now(UTC) - timedelta(seconds=1)
    await change_run(session_factory, ending, must_end_by=past)
    async with session_factory() as session:
        # This is what finish_run does while it saves the result.
        await session.get_one(AgentRun, ending, with_for_update=True)
        async with asyncio.timeout(5), session_factory() as timer:
            await find_new_problems(timer)
    await finish_run(session_factory, ending, RunDetails(), None)
    assert (await read_runs())[0].status is RunStatus.FINISHED
    assert await open_cases(ana) == []


# --- What the owner sees ------------------------------------------------------


async def test_the_report(
    ana: AsyncClient, run: Run, register, submit: Submit, session_factory
) -> None:
    await run(model_that(FINISH, tokens=10_000))
    await run(broken_model())
    await run(broken_model())
    old = await start(session_factory)
    long_ago = datetime.now(UTC) - timedelta(days=8)
    await change_run(session_factory, old, started_at=long_ago)
    await submit()
    await submit(**REFUND)

    report = (await ana.get("/agents/report")).json()
    assert len(report["agents"]) == len(AgentName)
    by_name = {agent["agent"]: agent for agent in report["agents"]}
    receptionist = by_name["receptionist"]
    assert receptionist["runs"] == 3
    assert receptionist["failures"] == {"model_unavailable": 2}
    assert (receptionist["actions_done"], receptionist["actions_waiting"]) == (1, 1)
    assert Decimal("0.02") <= Decimal(receptionist["dollars"]) < Decimal("0.03")
    assert by_name["call_summary"]["runs"] == 0

    month = (await ana.get("/agents/report", params={"days": 30})).json()
    assert sum(agent["runs"] for agent in month["agents"]) == 4


async def test_the_list_of_runs(ana: AsyncClient, run: Run) -> None:
    await run(model_that(FINISH))
    await run(broken_model())

    async def show(**choice: Any) -> list[str]:
        answer = await ana.get("/agents/runs", params=choice)
        return [saved["status"] for saved in answer.json()]

    assert await show() == ["failed", "finished"]
    assert await show(status="failed") == ["failed"]
    assert await show(agent="call_summary") == []
    [newest] = (await ana.get("/agents/runs", params={"limit": 1})).json()
    assert await show(before=newest["started_at"]) == ["finished"]


async def test_who_may_see_the_runs(login: Login, visitor: AsyncClient) -> None:
    tom = await login("tom@example.com", Role.TECHNICIAN)
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    for address in ("/agents/runs", "/agents/report"):
        assert (await visitor.get(address)).status_code == 401
        assert (await tom.get(address)).status_code == 403
        assert (await bob.get(address)).status_code == 200
