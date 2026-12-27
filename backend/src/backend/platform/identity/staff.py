"""Rules for managing staff: who may change whom, and what is never allowed."""

import logging

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.models import PasswordLink, Role, User, UserLogin

logger = logging.getLogger(__name__)

MANAGER_ROLES = {Role.OWNER, Role.ADMINISTRATOR}


def check_may_manage(manager: User, role: Role) -> None:
    """Stop unless this manager may work with people who have this role.

    Without the second rule, an administrator could make themselves an owner,
    or create a password link for an owner and take over that account.
    """
    if manager.role not in MANAGER_ROLES:
        raise NotAllowedError("Only owners and administrators can manage staff.")
    if role is Role.OWNER and manager.role is not Role.OWNER:
        raise NotAllowedError("Only an owner can manage owners.")


def check_may_change(manager: User, user: User) -> None:
    """Stop unless this manager may change this person or their password.

    Without the second rule, another administrator could create a password link
    for the approver, log in as them, and approve their own requests.
    """
    check_may_manage(manager, user.role)
    if user.is_approver and manager.role is not Role.OWNER:
        raise NotAllowedError("Only an owner can manage the approver.")


async def list_staff(session: AsyncSession) -> list[User]:
    return list(await session.scalars(select(User).order_by(User.full_name)))


async def change_staff_member(
    session: AsyncSession,
    manager: User,
    user: User,
    role: Role | None,
    is_active: bool | None,
) -> None:
    """Change a role, or switch a person on or off. None means "keep as it is"."""
    new_role = user.role if role is None else role
    new_is_active = user.is_active if is_active is None else is_active

    # Check both roles: the one the person has now and the one they would get.
    check_may_change(manager, user)
    check_may_manage(manager, new_role)

    if new_role is not Role.OWNER or not new_is_active:
        await check_another_owner_remains(session, user)

    user.role = new_role
    user.is_active = new_is_active
    if new_role is not Role.ADMINISTRATOR or not new_is_active:
        # If they become administrator again later, the owner must choose again.
        user.is_approver = False
    if not new_is_active:
        # Remove the logins and links too. Otherwise the old ones would work
        # again if this person were switched on later.
        await session.execute(delete(UserLogin).where(UserLogin.user_id == user.id))
        await session.execute(
            delete(PasswordLink).where(PasswordLink.user_id == user.id)
        )
    await session.commit()


async def choose_approver(
    session: AsyncSession, owner: User, chosen: User | None
) -> None:
    """Let one administrator approve waiting actions, or nobody if None.

    The owners can always approve. This replaces the person chosen before.
    """
    if owner.role is not Role.OWNER:
        raise NotAllowedError("Only an owner can choose who approves.")

    # The lock makes a second owner who chooses at the same moment wait.
    # populate_existing reads the newest values, not the ones we already had.
    administrators = list(
        await session.scalars(
            select(User)
            .where(User.role == Role.ADMINISTRATOR, User.is_active)
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if chosen is not None and chosen not in administrators:
        raise ConflictError("Choose an active administrator.")

    # First nobody, then the new one. The database never allows two.
    for administrator in administrators:
        administrator.is_approver = False
    await session.flush()
    if chosen is not None:
        chosen.is_approver = True
    await session.commit()
    logger.info("User %s chose %s as approver", owner.id, chosen and chosen.id)


async def find_responsible_person(session: AsyncSession) -> User | None:
    """Return the person the system reports to: the approver, or else an owner."""
    return await session.scalar(
        select(User)
        .where(User.is_active, or_(User.is_approver, User.role == Role.OWNER))
        .order_by(User.is_approver.desc(), User.created_at)
        .limit(1)
    )


async def check_another_owner_remains(session: AsyncSession, user: User) -> None:
    """Stop if this person is the last active owner."""
    # with_for_update() locks the owners' rows until we commit. So if two owners
    # remove each other at the same moment, the second one has to wait, and
    # then sees that only one owner is left.
    owner_ids = await session.scalars(
        select(User.id)
        .where(User.role == Role.OWNER, User.is_active)
        .order_by(User.id)
        .with_for_update()
    )
    if list(owner_ids) == [user.id]:
        raise ConflictError(
            "This is the last active owner. Make someone else owner first."
        )
