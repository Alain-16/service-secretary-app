"""Finds the actions and runs that got stuck, and gives them to a person."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.control.gateway.requests import ActionStatus
from backend.control.gateway.submit import UNFINISHED
from backend.control.models import (
    ActionRecord,
    ApprovalRequest,
    ExceptionCase,
    ExceptionKind,
)
from backend.control.runs.records import close_interrupted

# Much longer than any action may take (see timeout_seconds in definitions.py).
# So after this time, the system must have stopped in the middle of it.
STUCK_AFTER = timedelta(minutes=10)


async def find_new_problems(session: AsyncSession) -> None:
    """Close what is stuck and open an exception for each, in one commit."""
    await close_expired(session)
    await close_stuck(session)
    await close_interrupted(session)
    await session.commit()


async def close_expired(session: AsyncSession) -> None:
    """Close the requests that nobody answered in time. Silence is never a yes."""
    expired = (
        select(ActionRecord)
        .join(ApprovalRequest)
        .where(
            ActionRecord.status == ActionStatus.NEEDS_APPROVAL,
            ApprovalRequest.expires_at <= datetime.now(UTC),
        )
    )
    for record in await session.scalars(lock(expired)):
        close(
            session,
            record,
            ActionStatus.EXPIRED,
            "Nobody approved this in time. It has not been done.",
            ExceptionKind.APPROVAL_EXPIRED,
        )


async def close_stuck(session: AsyncSession) -> None:
    """Close what was busy when the system stopped, for example a power failure."""
    # An approved action starts again when someone approves it, so count from
    # there. greatest() takes the latest moment and ignores an empty one.
    started_at = func.greatest(ActionRecord.created_at, ApprovalRequest.decided_at)
    stuck = (
        select(ActionRecord)
        .outerjoin(ApprovalRequest)
        .where(
            ActionRecord.status.in_(UNFINISHED),
            started_at <= datetime.now(UTC) - STUCK_AFTER,
        )
    )
    for record in await session.scalars(lock(stuck)):
        if record.status is ActionStatus.RUNNING:
            close(
                session,
                record,
                ActionStatus.OUTCOME_UNKNOWN,
                "We do not know if this was done. A person must check first.",
                ExceptionKind.OUTCOME_UNKNOWN,
            )
        else:
            close(
                session,
                record,
                ActionStatus.FAILED,
                "The system stopped before this began. It has not been done.",
                ExceptionKind.NEVER_STARTED,
            )


def lock(actions: Select[tuple[ActionRecord]]) -> Select[tuple[ActionRecord]]:
    """Lock the actions, and leave out those that someone is changing now.

    So if two people open the list at once, only one of them closes an action.
    """
    return actions.with_for_update(of=ActionRecord, skip_locked=True).execution_options(
        populate_existing=True
    )


def close(
    session: AsyncSession,
    record: ActionRecord,
    status: ActionStatus,
    reason: str,
    kind: ExceptionKind,
) -> None:
    record.status = status
    record.reason = reason
    record.finished_at = func.now()
    session.add(ExceptionCase(action_id=record.id, kind=kind))
