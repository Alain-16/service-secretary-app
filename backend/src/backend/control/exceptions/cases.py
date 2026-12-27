"""What a person does with an exception: look, take it, and close it."""

import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.control.exceptions.finding import find_new_problems
from backend.control.gateway.requests import ActionStatus
from backend.control.models import AgentRun, ExceptionCase, ExceptionKind, Resolution
from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role, User
from backend.platform.identity.staff import MANAGER_ROLES

logger = logging.getLogger(__name__)

CLOSED_CASES_SHOWN = 100


async def list_open(session: AsyncSession) -> list[ExceptionCase]:
    """Return the open exceptions: unknown results first, then the oldest."""
    await find_new_problems(session)
    return list(
        await session.scalars(
            select(ExceptionCase)
            .where(ExceptionCase.resolution.is_(None))
            .order_by(
                # False comes before True, so the urgent kind is on top.
                ExceptionCase.kind != ExceptionKind.OUTCOME_UNKNOWN,
                ExceptionCase.created_at,
            )
        )
    )


async def list_closed(session: AsyncSession) -> list[ExceptionCase]:
    return list(
        await session.scalars(
            select(ExceptionCase)
            .where(ExceptionCase.resolution.is_not(None))
            .order_by(ExceptionCase.closed_at.desc())
            .limit(CLOSED_CASES_SHOWN)
        )
    )


@dataclass(frozen=True)
class FailedRuns:
    count: int
    last_at: datetime


async def count_failed_runs(
    session: AsyncSession, cases: list[ExceptionCase]
) -> dict[UUID, FailedRuns]:
    """For each case about an agent: how often did it fail, and when last?"""
    rows = await session.execute(
        select(AgentRun.case_id, func.count(), func.max(AgentRun.finished_at))
        .where(AgentRun.case_id.in_([case.id for case in cases]))
        .group_by(AgentRun.case_id)
    )
    return {case_id: FailedRuns(count, last_at) for case_id, count, last_at in rows}


def find_active_taker(case: ExceptionCase) -> User | None:
    """Return who took it, but only if that person can still work on it."""
    taker = case.taker
    if taker is None or not taker.is_active or taker.role not in MANAGER_ROLES:
        return None
    return taker


async def take(session: AsyncSession, user: User, case_id: UUID) -> None:
    """Say "I am working on this", so two people do not do the same work."""
    case = await lock_open_case(session, case_id)
    taker = find_active_taker(case)
    if taker is not None and taker.id != user.id and user.role is not Role.OWNER:
        raise ConflictError("Someone else is already working on this.")
    case.taken_by = user.id
    case.taken_at = func.now()
    await session.commit()
    logger.info("User %s took exception %s", user.id, case_id)


async def close_case(
    session: AsyncSession,
    user: User,
    case_id: UUID,
    resolution: Resolution,
    note: str,
    action_was_done: bool | None,
) -> None:
    """Close it with a note. For an unknown result, also say what happened."""
    case = await lock_open_case(session, case_id)
    if case.kind is ExceptionKind.OUTCOME_UNKNOWN:
        if action_was_done is None or resolution is not Resolution.RESOLVED:
            raise ConflictError("Check it first, and then say if it was done.")
        save_real_outcome(case, action_was_done)
    elif action_was_done is not None:
        raise ConflictError("Only an unknown result needs this answer.")

    case.resolution = resolution
    case.note = note
    case.closed_by = user.id
    case.closed_at = func.now()
    await session.commit()
    logger.info("User %s closed exception %s: %s", user.id, case_id, resolution)


def save_real_outcome(case: ExceptionCase, was_done: bool) -> None:
    """Correct the action itself, because agents read the result there."""
    action = case.action
    if was_done:
        action.status = ActionStatus.CONFIRMED
        action.reason = "A person checked this. It was done."
    else:
        action.status = ActionStatus.FAILED
        action.reason = "A person checked this. It was not done."


async def lock_open_case(session: AsyncSession, case_id: UUID) -> ExceptionCase:
    """The lock lets one person change it at a time."""
    case = await session.get_one(
        ExceptionCase, case_id, with_for_update=True, populate_existing=True
    )
    if case.resolution is not None:
        raise ConflictError("This was already closed.")
    return case
