"""Approve or decline one exact action that waits for a person."""

import logging
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import AgentName
from backend.control.exceptions.finding import find_new_problems
from backend.control.gateway.requests import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    Actor,
    AgentActor,
    StaffActor,
)
from backend.control.gateway.submit import SessionFactory, check_and_run
from backend.control.models import ActionRecord, ApprovalAnswer, ApprovalRequest
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.models import User
from backend.platform.logs import correlation_id

logger = logging.getLogger(__name__)


async def list_waiting(session: AsyncSession) -> list[ActionRecord]:
    """Return the actions that wait for a decision, the most urgent first."""
    await find_new_problems(session)
    return list(
        await session.scalars(
            select(ActionRecord)
            .join(ApprovalRequest)
            .where(ActionRecord.status == ActionStatus.NEEDS_APPROVAL)
            .order_by(ApprovalRequest.expires_at)
        )
    )


async def approve(
    session_factory: SessionFactory, user: User, action_id: UUID
) -> ActionResult:
    """Say yes, check everything again, and do exactly what was asked."""
    async with session_factory() as session:
        record = await lock_waiting_action(session, user, action_id)
        actor = await find_actor(session, record)
        save_answer(record, user, ApprovalAnswer.APPROVED, note=None)
        # "Received" means: nothing was done yet. That is still true.
        record.status = ActionStatus.RECEIVED
        record.reason = None
        await session.commit()
    logger.info("User %s approved action %s", user.id, action_id)

    # Copy the details from our own record. The person who approves cannot change
    # them, so they get exactly what they saw (rule G6).
    request = ActionRequest(
        key=record.key,
        action=record.action,
        target_id=record.target_id,
        expected_version=record.expected_version,
        input=record.input,
    )
    # Logs and events belong to the call that started this, not to the click.
    previous = correlation_id.set(record.correlation_id)
    try:
        return await check_and_run(session_factory, action_id, actor, request)
    finally:
        correlation_id.reset(previous)


async def decline(
    session: AsyncSession, user: User, action_id: UUID, note: str | None
) -> None:
    """Say no. The note is for the staff, so the agent does not receive it."""
    record = await lock_waiting_action(session, user, action_id)
    save_answer(record, user, ApprovalAnswer.DECLINED, note)
    record.status = ActionStatus.DECLINED
    record.reason = "This was declined. It has not been done."
    record.finished_at = func.now()
    await session.commit()
    logger.info("User %s declined action %s", user.id, action_id)


async def lock_waiting_action(
    session: AsyncSession, user: User, action_id: UUID
) -> ActionRecord:
    """Return the action, but only if this person can decide about it now."""
    if not user.may_approve:
        raise NotAllowedError("Only an owner or the chosen approver can decide.")

    await find_new_problems(session)
    # The lock lets one person decide at a time. A second click waits here, and
    # then sees that the action is not waiting any more.
    record = await session.get_one(
        ActionRecord, action_id, with_for_update=True, populate_existing=True
    )
    if record.status is ActionStatus.EXPIRED:
        raise ConflictError("This request expired, so nothing was done.")
    if record.status is not ActionStatus.NEEDS_APPROVAL or record.approval is None:
        raise ConflictError("This action is not waiting for a decision.")
    return record


def save_answer(
    record: ActionRecord, user: User, answer: ApprovalAnswer, note: str | None
) -> None:
    record.approval.answer = answer
    record.approval.decided_by = user.id
    record.approval.decided_at = func.now()
    record.approval.note = note


async def find_actor(session: AsyncSession, record: ActionRecord) -> Actor:
    """Return who asked for it, with the role that this person has today."""
    if record.agent is not None:
        asked_by = tuple(AgentName(agent) for agent in record.asked_by)
        return AgentActor(AgentName(record.agent), asked_by)
    staff_member = await session.get_one(User, record.staff_id)
    if not staff_member.is_active:
        raise ConflictError("The person who asked for this has left. Decline it.")
    return StaffActor.from_user(staff_member)
