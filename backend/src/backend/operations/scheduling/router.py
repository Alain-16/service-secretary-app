"""API addresses to see, add and remove the teams that do the visits."""

from collections.abc import Sequence
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import CalendarPort
from backend.operations.scheduling.teams import add_team, list_teams, remove_team
from backend.platform.database import DatabaseSession
from backend.platform.errors import NotAllowedError
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.models import Role, User


async def get_manager(user: CurrentUser) -> User:
    if user.role not in (Role.OWNER, Role.ADMINISTRATOR):
        raise NotAllowedError("Only an owner or administrator may manage bookings")
    return user


def get_calendar(request: Request) -> CalendarPort:
    """api.py puts the calendar there when the app starts."""
    calendar = request.app.state.calendar
    if calendar is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Set GOOGLE_CALENDAR_KEY in .env first"
        )
    return calendar


Manager = Annotated[User, Depends(get_manager)]
Calendar = Annotated[CalendarPort, Depends(get_calendar)]

router = APIRouter(
    prefix="/teams", tags=["booking"], dependencies=[Depends(get_manager)]
)


class TeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
    ]
    # It looks like an email address. In Google Calendar it is in the settings of the
    # calendar, under "Integrate calendar".
    calendar_id: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            to_lower=True,
            max_length=255,
            pattern=r"^[^\s@/]+@[^\s@/]+$",
        ),
    ]


class TeamResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    calendar_id: str
    added_at: datetime


@router.get("", response_model=list[TeamResponse])
async def show_teams(session: DatabaseSession) -> Sequence[Team]:
    return await list_teams(session)


@router.post("", response_model=TeamResponse, status_code=status.HTTP_201_CREATED)
async def create_team(
    details: TeamRequest, manager: Manager, calendar: Calendar, session: DatabaseSession
) -> Team:
    return await add_team(session, calendar, manager, details.name, details.calendar_id)


@router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(team_id: UUID, session: DatabaseSession) -> None:
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such team")
    await remove_team(session, team)
