"""What the owner lets the agents do by themselves."""

import logging
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.actions import GRANTABLE_ACTIONS, Action, AgentName
from backend.business_setup.models import ActionPermission
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.models import Role, User

logger = logging.getLogger(__name__)


class PermissionLevel(StrEnum):
    ASK_FIRST = "ask_first"
    GRANTED = "granted"
    CRITICAL = "critical"


@dataclass(frozen=True)
class Permission:
    """The answer for one action, right now."""

    level: PermissionLevel
    # Which grant allowed it, to record with the action. None if none did.
    grant_id: UUID | None = None


async def find_permission(
    session: AsyncSession, action: Action, agent: AgentName
) -> Permission:
    """May this agent do this by itself? Without a grant, the answer is no."""
    # First, so that no row in the table can ever allow a critical action.
    if action not in GRANTABLE_ACTIONS:
        return Permission(PermissionLevel.CRITICAL)

    grant_id = await session.scalar(
        select(ActionPermission.id).where(
            ActionPermission.action == action,
            ActionPermission.revoked_at.is_(None),
            or_(ActionPermission.agent.is_(None), ActionPermission.agent == agent),
        )
    )
    if grant_id is None:
        return Permission(PermissionLevel.ASK_FIRST)
    return Permission(PermissionLevel.GRANTED, grant_id)


async def list_permissions(session: AsyncSession) -> list[ActionPermission]:
    """Return every permission ever given, newest first."""
    return list(
        await session.scalars(
            select(ActionPermission).order_by(ActionPermission.granted_at.desc())
        )
    )


async def grant(
    session: AsyncSession, owner: User, action: Action, agent: AgentName | None
) -> ActionPermission:
    """Let one agent, or every agent if None, do this without asking."""
    check_is_owner(owner)
    if action not in GRANTABLE_ACTIONS:
        raise ConflictError("This is a critical action. You approve it every time.")

    await wait_for_other_changes(session)
    active = list(
        await session.scalars(
            select(ActionPermission).where(
                ActionPermission.action == action,
                ActionPermission.revoked_at.is_(None),
            )
        )
    )
    if any(permission.agent in (None, agent) for permission in active):
        raise ConflictError("This was already allowed.")

    if agent is None:
        # One permission for everyone replaces the ones for single agents. Then
        # taking it back really stops everyone.
        for permission in active:
            end(permission, owner)

    permission = ActionPermission(action=action, agent=agent, granted_by=owner.id)
    session.add(permission)
    await session.commit()
    logger.info("User %s allowed %s for %s", owner.id, action, agent or "every agent")
    return permission


async def revoke(
    session: AsyncSession, owner: User, permission: ActionPermission
) -> None:
    """Take a permission back. It counts from the next check on."""
    check_is_owner(owner)
    await wait_for_other_changes(session)
    await session.refresh(permission)
    if permission.revoked_at is not None:
        # Do not answer "done": a newer permission may allow the same action.
        raise ConflictError("This permission already ended. Look at the current list.")
    end(permission, owner)
    await session.commit()
    logger.info("User %s took back permission %s", owner.id, permission.id)


def check_is_owner(user: User) -> None:
    if user.role is not Role.OWNER:
        raise NotAllowedError("Only an owner can decide what the agents may do.")


async def wait_for_other_changes(session: AsyncSession) -> None:
    """Let one person change permissions at a time. Agents can still read them."""
    await session.execute(
        text("LOCK TABLE action_permissions IN SHARE ROW EXCLUSIVE MODE")
    )


def end(permission: ActionPermission, owner: User) -> None:
    permission.revoked_by = owner.id
    permission.revoked_at = func.now()
