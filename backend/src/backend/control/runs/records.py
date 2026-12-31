"""Saves every run of an agent: what it used, what it cost, and how it ended.

A record never contains the message, the answer or a tool's input, because those
can contain a customer's details.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.business_setup.contract import AgentName
from backend.control.models import (
    AgentRun,
    ExceptionCase,
    ExceptionKind,
    FailureKind,
    RunStatus,
)
from backend.platform.logs import current_correlation_id

logger = logging.getLogger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]

# A run stops itself at its time limit. If it is still open this long after that,
# the system must have stopped in the middle of it.
EXTRA_TIME = timedelta(minutes=5)


@dataclass
class RunDetails:
    """What the harness writes down while an agent works."""

    models: list[str] = field(default_factory=list)
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    dollars: Decimal | None = Decimal(0)  # None if we do not know the price
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class AgentAnswer:
    """What a workflow receives from an agent: an output, or why there is none."""

    output: dict[str, Any] | None = None
    failure: FailureKind | None = None


async def start_run(
    session_factory: SessionFactory,
    agent: AgentName,
    version: str,
    max_seconds: float,
    max_dollars: Decimal,
    work_id: str,
    parent_id: UUID | None = None,
) -> UUID:
    """Save the run before it begins, so a crash cannot hide it."""
    run_id = uuid4()
    async with session_factory() as session:
        if parent_id is None:
            await close_earlier_attempt(session, work_id)
        session.add(
            AgentRun(
                id=run_id,
                agent=agent,
                version=version,
                correlation_id=current_correlation_id(),
                parent_id=parent_id,
                work_id=work_id,
                must_end_by=datetime.now(UTC)
                + timedelta(seconds=max_seconds)
                + EXTRA_TIME,
                # We do not know the cost yet, so count the most that it may be.
                dollars=max_dollars,
            )
        )
        await session.commit()
    return run_id


async def close_earlier_attempt(session: AsyncSession, work_id: str) -> None:
    """The same work starts again, so what was busy with it must have crashed.

    Nobody has to look at that, because the work is being done now.
    """
    await session.execute(
        update(AgentRun)
        .where(AgentRun.work_id == work_id, AgentRun.status == RunStatus.RUNNING)
        .values(status=RunStatus.RESTARTED, finished_at=func.now())
    )


async def finish_run(
    session_factory: SessionFactory,
    run_id: UUID,
    details: RunDetails,
    failure: FailureKind | None,
) -> None:
    """Save how it ended. A failure also reaches a person, in the same commit."""
    async with session_factory() as session:
        run = await session.get_one(AgentRun, run_id, with_for_update=True)
        if run.status is not RunStatus.RUNNING:
            logger.warning("Run %s ended after we gave up on it", run_id)
            return
        run.models = details.models
        run.steps = details.steps
        run.input_tokens = details.input_tokens
        run.output_tokens = details.output_tokens
        run.tool_calls = details.tool_calls
        # Without a known price, keep the highest possible cost from start_run.
        if details.dollars is not None:
            run.dollars = details.dollars
        if failure is None:
            run.status = RunStatus.FINISHED
            run.finished_at = func.now()
        else:
            await mark_failed(session, run, failure)
        await session.commit()


async def find_costs(
    session: AsyncSession, correlation_ids: Sequence[UUID]
) -> dict[UUID, Decimal]:
    """Return what the agents cost for each of these IDs."""
    rows = await session.execute(
        select(AgentRun.correlation_id, func.sum(AgentRun.dollars))
        .where(AgentRun.correlation_id.in_(correlation_ids))
        .group_by(AgentRun.correlation_id)
    )
    return {found_id: dollars for found_id, dollars in rows}


async def close_interrupted(session: AsyncSession) -> None:
    """Close the runs that were busy when the system stopped."""
    interrupted = (
        select(AgentRun)
        .where(
            AgentRun.status == RunStatus.RUNNING,
            AgentRun.must_end_by <= datetime.now(UTC),
        )
        # Always the same order. Otherwise two processes could each hold an
        # exception that the other one needs, and wait for each other forever.
        .order_by(AgentRun.agent)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    for run in await session.scalars(interrupted):
        await mark_failed(session, run, FailureKind.INTERRUPTED)


async def mark_failed(
    session: AsyncSession, run: AgentRun, failure: FailureKind
) -> None:
    run.case_id = await find_or_open_case(session, run.agent, failure)
    run.status = RunStatus.FAILED
    run.failure = failure
    run.finished_at = func.now()


async def find_or_open_case(
    session: AsyncSession, agent: str, failure: FailureKind
) -> UUID:
    """Return the open exception for this agent and problem, or open one.

    If OpenAI is down for an hour, 200 runs may fail. A person needs one line that
    says "200 times", and not 200 lines.
    """
    case_id = await session.scalar(
        insert(ExceptionCase)
        .values(kind=ExceptionKind.AGENT_FAILED, agent=agent, failure=failure)
        # Changes nothing, but it locks the open case and returns its ID. So
        # nobody can close the case until this run belongs to it.
        .on_conflict_do_update(
            index_elements=["agent", "failure"],
            index_where=text("resolution IS NULL"),
            set_={"agent": agent},
        )
        .returning(ExceptionCase.id)
    )
    assert case_id is not None
    return case_id
