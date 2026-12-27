import logging

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import AgentName
from backend.control.models import AgentStop
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.models import User

logger = logging.getLogger(__name__)


async def is_agent_stopped(session: AsyncSession, *agents: AgentName) -> bool:
    """Is one of these agents stopped, or are all agents stopped?"""
    stop = await session.scalar(
        select(AgentStop.id)
        .where(
            AgentStop.restarted_at.is_(None),
            or_(AgentStop.agent.is_(None), AgentStop.agent.in_(agents)),
        )
        .limit(1)
    )
    return stop is not None


async def list_active_stops(session: AsyncSession) -> list[AgentStop]:
    return list(
        await session.scalars(select(AgentStop).where(AgentStop.restarted_at.is_(None)))
    )


async def stop_agent(
    session: AsyncSession, user: User, agent: AgentName | None, note: str
) -> None:
    """Stop one agent, or every agent if None. It counts from the next step on."""
    # In an emergency, two people may click at once. The second click changes
    # nothing, and is not an error: the agent is stopped, as they wanted.
    await session.execute(
        insert(AgentStop)
        .values(agent=agent, note=note, stopped_by=user.id)
        .on_conflict_do_nothing()
    )
    await session.commit()
    logger.warning("User %s stopped %s", user.id, agent or "every agent")


async def restart_agent(
    session: AsyncSession, user: User, agent: AgentName | None
) -> None:
    """End one stop. An agent that was also stopped separately stays stopped."""
    if not user.may_approve:
        raise NotAllowedError("Only an owner or the chosen approver can restart.")
    ended = await session.scalar(
        update(AgentStop)
        .where(
            AgentStop.restarted_at.is_(None),
            AgentStop.agent.is_not_distinct_from(agent),
        )
        .values(restarted_by=user.id, restarted_at=func.now())
        .returning(AgentStop.id)
    )
    if ended is None:
        raise ConflictError("This was not stopped. Look at the current list.")
    await session.commit()
    logger.warning("User %s restarted %s", user.id, agent or "every agent")
