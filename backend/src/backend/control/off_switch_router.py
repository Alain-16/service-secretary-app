from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from backend.business_setup.contract import AgentName
from backend.control.history_router import check_may_read_history
from backend.control.off_switch import list_active_stops, restart_agent, stop_agent
from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import CurrentUser

router = APIRouter(
    prefix="/agents", tags=["agents"], dependencies=[Depends(check_may_read_history)]
)


class StopResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    agent: AgentName | None
    note: str
    stopped_by: UUID
    stopped_at: datetime


class AgentsOverview(BaseModel):
    running: list[AgentName]
    stops: list[StopResponse]


class RestartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    agent: AgentName | None


class StopRequest(RestartRequest):
    note: str = Field(min_length=1, max_length=1000)


@router.get("")
async def show_agents(session: DatabaseSession) -> AgentsOverview:
    stops = await list_active_stops(session)
    stopped = {stop.agent for stop in stops}

    return AgentsOverview(
        running=[a for a in AgentName if None not in stopped and a not in stopped],
        stops=[StopResponse.model_validate(stop) for stop in stops],
    )


@router.post("/stop")
async def stop(
    details: StopRequest, user: CurrentUser, session: DatabaseSession
) -> AgentsOverview:
    await stop_agent(session, user, details.agent, details.note)
    return await show_agents(session)


@router.post("/restart")
async def restart(
    details: RestartRequest, user: CurrentUser, session: DatabaseSession
) -> AgentsOverview:
    await restart_agent(session, user, details.agent)
    return await show_agents(session)
