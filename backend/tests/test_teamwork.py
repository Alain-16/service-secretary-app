"""Agents help each other, but never get around a limit or a permission."""

import asyncio
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from dbos import DBOS
from httpx2 import AsyncClient
from pydantic_ai.messages import ToolCallPart
from sqlalchemy import select
from team import Answer, Question, TeamModel, ask, make_agent, say
from test_approvals import ana  # noqa: F401
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    count_visits,
    owner,
    read_record,
    register,
    submit,
)

from backend.assistant.harness import subagents
from backend.assistant.harness.definition import AgentLimits, AgentTool, ToolContext
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.runners.text import run_agent
from backend.assistant.harness.subagents import tool_to_ask, work_for_workflow
from backend.business_setup.contract import Action, AgentName
from backend.business_setup.permissions import grant
from backend.control.contract import (
    ActionRequest,
    AgentActor,
    AgentAnswer,
    submit_action,
)
from backend.control.models import AgentRun, ExceptionCase
from backend.control.workflows.agent_step import ask_agent
from backend.control.workflows.engine import get_agent_worker, run_workflow_engine
from backend.platform.errors import ConflictError

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

RECEPTIONIST = AgentName.RECEPTIONIST
READER = AgentName.DOCUMENT_READER
OPERATIONS = AgentName.OPERATIONS_TOOL
SUMMARY = AgentName.CALL_SUMMARY
CRASHING_AGENT = Path(__file__).parent / "crashing_agent.py"

HELPED = AgentActor(OPERATIONS, asked_by=(RECEPTIONIST,))


def receptionist_with(*helpers, **changes: Any):
    tools = [tool_to_ask(helper, "Ask for help") for helper in helpers]
    return make_agent(RECEPTIONIST, *tools, **changes)


Run = Callable[..., Awaitable[Answer]]


@pytest.fixture
def run(session_factory) -> Run:
    async def run_team(definition, team: TeamModel) -> Answer:
        context = ToolContext(definition.name, session_factory)
        return await run_agent(definition, team.model, context, "Hello")

    return run_team


@pytest.fixture
def read_runs(session_factory) -> Callable[[], Awaitable[list[AgentRun]]]:
    async def read() -> list[AgentRun]:
        async with session_factory() as session:
            query = select(AgentRun).order_by(AgentRun.started_at)
            return list(await session.scalars(query))

    return read


# --- Asking for help ----------------------------------------------------------


async def test_an_agent_asks_another_one(run: Run, read_runs) -> None:
    team = TeamModel(
        tokens=10_000,
        receptionist=[ask(READER, "Which model is this?"), say("It is a Rheem.")],
        document_reader=[say("Rheem XE40")],
    )
    answer = await run(receptionist_with(make_agent(READER)), team)
    assert answer.text == "It is a Rheem."
    assert "Which model is this?" in team.received["document_reader"][0]
    assert "Hello" not in team.received["document_reader"][0]
    assert "Rheem XE40" in team.received["receptionist"][1]

    asking, helping = await read_runs()
    assert (asking.agent, asking.parent_id) == ("receptionist", None)
    assert (helping.agent, helping.parent_id) == ("document_reader", asking.id)
    assert helping.correlation_id == asking.correlation_id
    assert helping.work_id == asking.work_id
    assert asking.tool_calls[0]["tool"] == "ask_document_reader"
    # Each run shows only its own cost, so the report does not count it twice.
    assert (asking.dollars, helping.dollars) == (Decimal("0.04"), Decimal("0.02"))


async def test_a_wrong_request_never_starts_the_helper(run: Run, read_runs) -> None:
    team = TeamModel(receptionist=[ask(READER, ""), say("Sorry")], document_reader=[])
    await run(receptionist_with(make_agent(READER)), team)
    assert len(await read_runs()) == 1


async def test_when_the_helper_fails_the_other_one_continues(
    ana: AsyncClient, run: Run, read_runs
) -> None:
    nonsense = ToolCallPart("final_result", {"wrong": 1})
    team = TeamModel(
        receptionist=[ask(READER), say("I take a message.")],
        document_reader=[nonsense, nonsense],
    )
    answer = await run(receptionist_with(make_agent(READER)), team)
    assert answer.text == "I take a message."
    assert "document_reader could not finish this" in team.received["receptionist"][1]
    asking, helping = await read_runs()
    assert (asking.status, helping.failure) == ("finished", "bad_answer")
    # One problem is one exception, and it names the right agent.
    [case] = (await ana.get("/exceptions")).json()
    assert case["agent"] == "document_reader"


async def test_a_stopped_helper_does_not_help(ana: AsyncClient, run: Run) -> None:
    stop = {"agent": "document_reader", "note": "It reads wrong numbers"}
    await ana.post("/agents/stop", json=stop)
    team = TeamModel(receptionist=[ask(READER), say("Later")], document_reader=[])
    assert (await run(receptionist_with(make_agent(READER)), team)).text == "Later"


def test_an_agent_without_an_input_type_cannot_be_asked() -> None:
    with pytest.raises(ValueError, match="input_type"):
        tool_to_ask(make_agent(READER, input_type=None), "Ask")


# --- Loops and long chains ----------------------------------------------------


async def test_agents_cannot_ask_each_other_in_a_circle(run: Run, read_runs) -> None:
    circle = tool_to_ask(make_agent(RECEPTIONIST), "Ask back")
    team = TeamModel(
        receptionist=[ask(READER), say("Done")],
        document_reader=[ask(RECEPTIONIST), say("I tried")],
    )
    await run(receptionist_with(make_agent(READER, circle)), team)
    assert "already waiting for this work" in team.received["document_reader"][1]
    assert len(await read_runs()) == 2


async def test_a_chain_has_at_most_three_agents(run: Run, read_runs) -> None:
    fourth = tool_to_ask(make_agent(AgentName.FIELD_NOTES), "Ask")
    third = tool_to_ask(make_agent(SUMMARY, fourth), "Ask")
    second = make_agent(READER, third)
    team = TeamModel(
        receptionist=[ask(READER), say("1")],
        document_reader=[ask(SUMMARY), say("2")],
        call_summary=[ask(AgentName.FIELD_NOTES), say("3")],
        field_notes=[],
    )
    await run(receptionist_with(second), team)
    assert "Too many agents" in team.received["call_summary"][1]
    first, second_run, third_run = await read_runs()
    assert (second_run.parent_id, third_run.parent_id) == (first.id, second_run.id)


# --- The limits of the agent that asks ----------------------------------------


async def test_a_slow_helper_leaves_time_for_an_answer(
    run: Run, read_runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def search(context: ToolContext, question: Question) -> str:
        await asyncio.sleep(30)
        return "Too late"

    monkeypatch.setattr(subagents, "SECONDS_TO_ANSWER", 2)
    tool = AgentTool("search", "Search", Question, search)
    team = TeamModel(
        receptionist=[ask(READER), say("I call you back.")],
        document_reader=[ToolCallPart("search", {"text": "x"})],
    )
    limits = AgentLimits(max_seconds=3)
    started = time.monotonic()
    answer = await run(receptionist_with(make_agent(READER, tool), limits=limits), team)
    assert answer.text == "I call you back."
    assert time.monotonic() - started < 3
    assert (await read_runs())[1].failure == "limit_reached"


async def test_without_time_the_helper_does_not_start(run: Run, read_runs) -> None:
    team = TeamModel(receptionist=[ask(READER), say("Sorry")], document_reader=[])
    limits = AgentLimits(max_seconds=subagents.SECONDS_TO_ANSWER)
    await run(receptionist_with(make_agent(READER), limits=limits), team)
    assert "no time or money left" in team.received["receptionist"][1]
    assert len(await read_runs()) == 1


async def test_helpers_share_the_money_of_the_agent_that_asks(
    run: Run, read_runs
) -> None:
    # Every step costs 0.02. The second time, only 0.09 - 0.04 - 0.02 = 0.03 is
    # left. The helper wants to use two steps, so it is stopped.
    def look_it_up(context: ToolContext, question: Question) -> Awaitable[str]:
        return asyncio.sleep(0, "Nothing")

    look = AgentTool("look", "Look", Question, look_it_up)
    again = ToolCallPart("look", {"text": "x"})
    team = TeamModel(
        tokens=10_000,
        receptionist=[ask(READER), ask(READER), say("Never said")],
        document_reader=[say("One"), again, say("Two")],
    )
    limits = AgentLimits(max_dollars=Decimal("0.09"))
    with pytest.raises(AgentFailedError) as failure:
        await run(receptionist_with(make_agent(READER, look), limits=limits), team)
    assert failure.value.kind == "limit_reached"
    asking, first, second = await read_runs()
    assert (first.status, second.failure) == ("finished", "limit_reached")
    assert asking.dollars + first.dollars + second.dollars == Decimal("0.10")


async def test_helpers_start_one_at_a_time(run: Run, read_runs) -> None:
    team = TeamModel(
        receptionist=[[ask(READER, "A"), ask(READER, "B")], say("Both")],
        document_reader=[say("a"), say("b")],
    )
    await run(receptionist_with(make_agent(READER)), team)
    _, first, second = await read_runs()
    assert first.finished_at <= second.started_at


# --- Permissions: asking a colleague gives nobody more rights -----------------


@pytest.fixture
def both_may_ask(register) -> None:
    register(agents=frozenset({RECEPTIONIST, OPERATIONS}))


async def allow(session_factory, owner, agent: AgentName) -> None:
    async with session_factory() as session:
        await grant(session, owner, Action.RESERVE_APPOINTMENT, agent)


async def test_every_agent_in_the_chain_needs_permission(
    ana: AsyncClient, owner, both_may_ask, submit: Submit, session_factory, count_visits
) -> None:
    # The owner allowed the receptionist, but not operations_tool.
    waiting = await submit(HELPED)
    assert waiting.status == "needs_approval"
    # Now both are allowed.
    await allow(session_factory, owner, OPERATIONS)
    assert (await submit(HELPED)).status == "confirmed"
    assert await count_visits() == 1

    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "confirmed"
    record = await read_record(session_factory, waiting.action_id)
    assert (record.agent, record.asked_by) == ("operations_tool", ["receptionist"])
    newest = (await ana.get("/actions")).json()
    assert newest[0]["asked_by"] == ["receptionist"]


async def test_an_approval_does_not_forget_who_asked(
    ana: AsyncClient, owner, both_may_ask, submit: Submit, register, count_visits
) -> None:
    waiting = await submit(HELPED)
    # Meanwhile, a new version of the code says that the receptionist may not ask.
    register(agents=frozenset({OPERATIONS}))
    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "rejected"
    assert await count_visits() == 0


async def test_the_agent_that_asks_cannot_borrow_a_permission(
    owner, submit: Submit, session_factory, register
) -> None:
    await allow(session_factory, owner, OPERATIONS)
    # call_summary may never book, so it cannot let operations_tool do it.
    register(agents=frozenset({OPERATIONS}))
    borrowed = AgentActor(OPERATIONS, asked_by=(SUMMARY,))
    result = await submit(borrowed)
    assert (result.status, result.reason) == (
        "rejected",
        "You may not ask for this action.",
    )
    # If it may ask, but the owner did not allow it, then a person decides.
    register(agents=frozenset({SUMMARY, OPERATIONS}))
    assert (await submit(borrowed)).status == "needs_approval"
    assert (await submit(AgentActor(OPERATIONS))).status == "confirmed"


async def test_stopping_an_agent_also_stops_its_requests_through_others(
    ana: AsyncClient, owner, both_may_ask, submit: Submit, session_factory
) -> None:
    await allow(session_factory, owner, OPERATIONS)
    await ana.post("/agents/stop", json={"agent": "receptionist", "note": "Stop"})
    result = await submit(HELPED)
    assert (result.status, result.reason) == ("rejected", "This agent is switched off.")
    assert (await submit(AgentActor(OPERATIONS))).status == "confirmed"


async def test_a_key_belongs_to_one_chain(
    owner, both_may_ask, submit: Submit, session_factory
) -> None:
    await submit(HELPED, key="maria-1")
    with pytest.raises(ConflictError):
        await submit(AgentActor(OPERATIONS), key="maria-1")


def booking_tool(then: Callable[[], None] = lambda: None) -> AgentTool:
    async def book(context: ToolContext, question: Question) -> str:
        request = ActionRequest(
            key=f"{context.work_id}:book",
            action="reserve_appointment",
            input={"day": question.text, "minutes": 60},
        )
        result = await submit_action(context.session_factory, context.actor, request)
        then()
        return result.status

    return AgentTool("book", "Book a visit", Question, book)


async def test_a_helper_acts_in_the_name_of_the_whole_chain(
    ana: AsyncClient, owner, both_may_ask, run: Run
) -> None:
    helper = make_agent(OPERATIONS, booking_tool())
    team = TeamModel(
        receptionist=[ask(OPERATIONS, "Book Monday"), say("I ask the owner.")],
        operations_tool=[ToolCallPart("book", {"text": "monday"}), say("It waits.")],
    )
    await run(receptionist_with(helper), team)
    assert "needs_approval" in team.received["operations_tool"][1]
    [action] = (await ana.get("/actions")).json()
    assert (action["agent"], action["asked_by"]) == (
        "operations_tool",
        ["receptionist"],
    )


# --- Work in the background ---------------------------------------------------


@pytest.fixture
async def engine(test_database: str, session_factory) -> AsyncIterator[None]:
    nonsense = ToolCallPart("final_result", {"wrong": 1})
    team = TeamModel(document_reader=[say("Page 1")], call_summary=[nonsense, nonsense])
    agents = {name: make_agent(name) for name in (READER, SUMMARY)}
    worker = partial(work_for_workflow, agents, team.model, session_factory)
    async with run_workflow_engine(test_database, session_factory, [], worker):
        yield


@DBOS.workflow(name="test_ask_two")
async def ask_two(started_by) -> list[AgentAnswer]:
    request = {"text": "Read this"}
    return [
        await ask_agent(READER, request, started_by),
        await ask_agent(SUMMARY, request, started_by),
    ]


async def test_a_workflow_gets_the_answer_or_the_reason(
    engine: None, read_runs
) -> None:
    click = uuid4()
    work = await DBOS.start_workflow_async(ask_two, click)
    good, bad = await asyncio.wait_for(work.get_result(), timeout=20)
    assert good == AgentAnswer(output={"unknown": [], "text": "Page 1"})
    assert bad == AgentAnswer(failure="bad_answer")
    first, second = await read_runs()
    assert {first.correlation_id, second.correlation_id} == {click}
    assert first.work_id != second.work_id


async def test_no_agents_without_a_worker() -> None:
    with pytest.raises(RuntimeError):
        get_agent_worker()


async def test_work_that_starts_again_does_nothing_twice(
    ana: AsyncClient, owner, session_factory, read_runs, count_visits
) -> None:
    class PowerFailure(BaseException):
        """Not an Exception, so our own code cannot catch it either."""

    def fail() -> None:
        raise PowerFailure

    async def work(tool: AgentTool, team: TeamModel) -> AgentAnswer:
        agents = {RECEPTIONIST: make_agent(RECEPTIONIST, tool)}
        return await work_for_workflow(
            agents, team.model, session_factory, RECEPTIONIST, {"text": "Go"}, "work-1"
        )

    script = [ToolCallPart("book", {"text": "monday"}), say("Booked")]
    with pytest.raises(BaseException) as crash:
        await work(booking_tool(then=fail), TeamModel(receptionist=script))
    assert "PowerFailure" in repr(crash.value)
    assert (await read_runs())[0].status == "running"

    answer = await work(booking_tool(), TeamModel(receptionist=script))
    assert answer.output["text"] == "Booked"
    assert await count_visits() == 1
    # Nobody has to look at the first attempt, because the work is done.
    assert [r.status for r in await read_runs()] == ["restarted", "finished"]
    assert (await ana.get("/exceptions")).json() == []


async def test_agents_continue_after_a_crash(
    session_factory, read_runs, tmp_path: Path
) -> None:
    diary = tmp_path / "diary.txt"

    async def live(which: str) -> int:
        command = [sys.executable, str(CRASHING_AGENT), str(diary), which]
        done = await asyncio.to_thread(subprocess.run, command, timeout=30)
        return done.returncode

    assert await live("first") == 1
    assert diary.read_text().split() == ["read", "crashed"]
    # The reader was finished, so nobody pays for it twice. The other one was
    # still busy, so it starts again.
    assert await live("second") == 0
    assert diary.read_text().split() == ["read", "crashed", "summarized", "Short"]

    runs = await read_runs()
    assert [(r.agent, r.status) for r in runs] == [
        ("document_reader", "finished"),
        ("call_summary", "restarted"),
        ("call_summary", "finished"),
    ]
    assert len({r.correlation_id for r in runs}) == 1
    async with session_factory() as session:
        assert (await session.scalars(select(ExceptionCase))).all() == []
