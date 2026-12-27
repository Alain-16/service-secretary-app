"""API addresses that show the owner what the agents did, and what it cost."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import func, select

from backend.business_setup.contract import AgentName
from backend.control.gateway.requests import ActionStatus
from backend.control.history_router import check_may_read_history
from backend.control.models import ActionRecord, AgentRun, FailureKind, RunStatus
from backend.platform.database import DatabaseSession

router = APIRouter(
    prefix="/agents",
    tags=["agents"],
    dependencies=[Depends(check_may_read_history)],
)


class RunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    agent: AgentName
    version: str
    # The same ID is on the actions of this run. See GET /actions.
    correlation_id: UUID
    parent_id: UUID | None  # the run of the agent that asked for this
    status: RunStatus
    failure: FailureKind | None
    case_id: UUID | None
    started_at: datetime
    finished_at: datetime | None
    models: list[str]
    steps: int
    input_tokens: int
    output_tokens: int
    dollars: Decimal
    tool_calls: list[dict[str, Any]]


class AgentReport(BaseModel):
    agent: AgentName
    runs: int = 0
    failures: dict[FailureKind, int] = {}
    dollars: Decimal = Decimal(0)
    actions_done: int = 0
    actions_waiting: int = 0  # for a person's approval


class Report(BaseModel):
    since: datetime
    agents: list[AgentReport]


@router.get("/runs", response_model=list[RunResponse])
async def show_runs(
    session: DatabaseSession,
    agent: AgentName | None = None,
    status: RunStatus | None = None,
    # All runs of one exception.
    case_id: UUID | None = None,
    # To see older ones, send the started_at of the last run you received.
    before: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AgentRun]:
    """Show the newest runs first."""
    query = select(AgentRun).order_by(AgentRun.started_at.desc()).limit(limit)
    if agent is not None:
        query = query.where(AgentRun.agent == agent)
    if status is not None:
        query = query.where(AgentRun.status == status)
    if case_id is not None:
        query = query.where(AgentRun.case_id == case_id)
    if before is not None:
        query = query.where(AgentRun.started_at < before)
    return list(await session.scalars(query))


@router.get("/report")
async def show_report(
    session: DatabaseSession, days: Annotated[int, Query(ge=1, le=90)] = 7
) -> Report:
    """Show for each agent: its runs, failures, cost and actions."""
    since = datetime.now(UTC) - timedelta(days=days)
    reports = {agent: AgentReport(agent=agent, failures={}) for agent in AgentName}

    runs = await session.execute(
        select(
            AgentRun.agent, AgentRun.failure, func.count(), func.sum(AgentRun.dollars)
        )
        .where(AgentRun.started_at >= since)
        .group_by(AgentRun.agent, AgentRun.failure)
    )
    for agent, failure, count, dollars in runs:
        report = reports[AgentName(agent)]
        report.runs += count
        report.dollars += dollars
        if failure is not None:
            report.failures[failure] = count

    actions = await session.execute(
        select(ActionRecord.agent, ActionRecord.status, func.count())
        .where(
            ActionRecord.agent.is_not(None),
            ActionRecord.status.in_(
                [ActionStatus.CONFIRMED, ActionStatus.NEEDS_APPROVAL]
            ),
            ActionRecord.created_at >= since,
        )
        .group_by(ActionRecord.agent, ActionRecord.status)
    )
    for agent, status, count in actions:
        report = reports[AgentName(agent)]
        if status is ActionStatus.CONFIRMED:
            report.actions_done = count
        else:
            report.actions_waiting = count

    return Report(since=since, agents=list(reports.values()))
