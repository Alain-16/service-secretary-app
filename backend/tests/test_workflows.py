"""Timers do their work, and work that was interrupted continues."""

import asyncio
import logging
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from dbos import DBOS
from sqlalchemy import select, text
from test_approvals import REFUND, make_overdue
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    owner,
    read_record,
    register,
    submit,
)

from backend.control.models import ExceptionCase
from backend.control.workflows import timers
from backend.control.workflows.engine import open_session, run_workflow_engine
from backend.control.workflows.timers import SCHEDULES

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

CRASHING_WORKER = Path(__file__).parent / "crashing_worker.py"


@pytest.fixture
async def engine(test_database: str, session_factory) -> AsyncIterator[None]:
    """The workflow engine with our real timers."""
    async with run_workflow_engine(test_database, session_factory, SCHEDULES):
        yield


async def run_now(schedule_name: str) -> str:
    """Run a timer at once, instead of waiting for its time."""
    # trigger_schedule has no async version, so it runs in a separate thread.
    started = await asyncio.to_thread(DBOS.trigger_schedule, schedule_name)
    run = await DBOS.retrieve_workflow_async(started.workflow_id)
    await asyncio.wait_for(run.get_result(), timeout=20)
    return started.workflow_id


async def list_schedule_names() -> set[str]:
    return {s["schedule_name"] for s in await DBOS.list_schedules_async()}


async def test_the_timer_finds_problems_when_nobody_looks(
    engine: None, owner, submit: Submit, session_factory
) -> None:
    waiting = await submit(**REFUND)
    await make_overdue(session_factory, waiting.action_id)
    await run_now("check-for-problems")

    record = await read_record(session_factory, waiting.action_id)
    assert record.status == "expired"
    async with session_factory() as session:
        case = (await session.scalars(select(ExceptionCase))).one()
    assert case.action_id == waiting.action_id


async def test_only_old_runs_are_deleted(
    engine: None, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Small batches, so that three old runs need more than one.
    monkeypatch.setattr(timers, "RUNS_PER_BATCH", 2)
    old = [await run_now("check-for-problems") for _ in range(3)]
    recent = await run_now("check-for-problems")
    async with session_factory() as session:
        for run_id, days in [*((run_id, 31) for run_id in old), (recent, 29)]:
            await session.execute(
                text(
                    "UPDATE dbos.workflow_status"
                    " SET completed_at = completed_at - :days * 86400000::bigint"
                    " WHERE workflow_uuid = :id"
                ),
                {"days": days, "id": run_id},
            )
        await session.commit()

    await run_now("delete-old-runs")
    left = await DBOS.list_workflows_async(workflow_ids=[*old, recent])
    assert [run.workflow_id for run in left] == [recent]


async def test_a_timer_that_we_remove_from_the_code_stops(
    test_database: str, session_factory
) -> None:
    async with run_workflow_engine(test_database, session_factory, SCHEDULES):
        assert await list_schedule_names() == {
            "check-for-problems",
            "delete-old-runs",
            "review-quiet-chats",
        }
    async with run_workflow_engine(test_database, session_factory, SCHEDULES[:1]):
        assert await list_schedule_names() == {"check-for-problems"}


async def test_work_may_finish_when_the_worker_stops(
    test_database: str, session_factory
) -> None:
    finished = []

    @DBOS.workflow(name="slow_work")
    async def slow_work() -> None:
        await asyncio.sleep(1.5)
        finished.append(True)

    async with run_workflow_engine(test_database, session_factory, []):
        await DBOS.start_workflow_async(slow_work)
    assert finished == [True]


async def test_the_logs_go_through_our_formatter(engine: None) -> None:
    logger = logging.getLogger("dbos")
    assert (logger.handlers, logger.propagate) == ([], True)


async def test_no_session_without_the_engine() -> None:
    with pytest.raises(RuntimeError):
        open_session()


def test_interrupted_work_continues_after_a_crash(
    test_database: str, tmp_path: Path
) -> None:
    diary = tmp_path / "diary.txt"

    def live(which: str) -> int:
        command = [sys.executable, str(CRASHING_WORKER), str(diary), which]
        return subprocess.run(command, timeout=20).returncode

    assert live("first") == 1
    assert diary.read_text().split() == ["prepared"]
    # The second life continues after the last finished step. It does not
    # prepare the message again.
    assert live("second") == 0
    assert diary.read_text().split() == ["prepared", "sent"]
