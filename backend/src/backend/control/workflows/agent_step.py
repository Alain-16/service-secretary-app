"""The step with which a workflow gives work to an agent."""

from typing import Any
from uuid import UUID

from dbos import DBOS

from backend.business_setup.contract import AgentName
from backend.control.runs.records import AgentAnswer
from backend.control.workflows.engine import get_agent_worker
from backend.platform.logs import correlation_id


@DBOS.step()
async def ask_agent(
    agent: AgentName, request: dict[str, Any], started_by: UUID
) -> AgentAnswer:
    """Give an agent one request, and wait for its answer.

    DBOS saves the answer. So after a crash, a finished agent is not asked again,
    and an agent that was still busy starts again with the same work_id.

    started_by is the correlation ID of the call or click behind this work. A
    workflow must keep it itself, because a crash wipes everything in memory.
    """
    work_id = f"{DBOS.workflow_id}:{DBOS.step_id}"
    previous = correlation_id.set(started_by)
    try:
        return await get_agent_worker()(agent, request, work_id)
    finally:
        correlation_id.reset(previous)
