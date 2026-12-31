"""The teams that do the visits, each with its own calendar."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.operations.scheduling.models import Team
from backend.operations.scheduling.ports import CalendarAccess, CalendarPort
from backend.platform.errors import ConflictError
from backend.platform.identity.models import User


async def list_teams(session: AsyncSession) -> Sequence[Team]:
    return (await session.scalars(select(Team).order_by(Team.name))).all()


async def add_team(
    session: AsyncSession,
    calendar: CalendarPort,
    user: User,
    name: str,
    calendar_id: str,
) -> Team:
    """Add a team, but only if we can really write in its calendar."""
    # Check it now, while the owner is here to repair it. Otherwise the first customer
    # who wants to book would find the mistake.
    await check_calendar(calendar, calendar_id)
    team = Team(name=name, calendar_id=calendar_id, added_by=user.id)
    session.add(team)
    try:
        await session.commit()
    except IntegrityError as error:
        await session.rollback()
        raise ConflictError("Another team has this name or this calendar") from error
    return team


async def check_calendar(calendar: CalendarPort, calendar_id: str) -> None:
    access = await calendar.find_access(calendar_id)
    if access is CalendarAccess.WRITE:
        return
    problem = (
        "We can read this calendar, but not write in it"
        if access is CalendarAccess.READ
        else "We cannot find this calendar"
    )
    raise ConflictError(
        f"{problem}. Share it with {calendar.address}, and choose the permission"
        ' "Make changes to events".'
    )


async def remove_team(session: AsyncSession, team: Team) -> None:
    """No new visits for this team. The visits in its calendar stay there."""
    await session.delete(team)
    await session.commit()
