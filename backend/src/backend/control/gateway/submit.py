import asyncio
import logging
from dataclasses import replace
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.control.gateway.checks import Decision, check_action
from backend.control.gateway.definitions import REGISTERED_ACTIONS, ActionContext
from backend.control.gateway.requests import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    Actor,
    StaffActor,
)
from backend.control.models import (
    ActionRecord,
    ApprovalRequest,
    ExceptionCase,
    ExceptionKind,
)
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.logs import current_correlation_id

logger = logging.getLogger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]

# In these two, something may still happen. The others are final for now.
UNFINISHED = {ActionStatus.RECEIVED, ActionStatus.RUNNING}


async def submit_action(
    session_factory: SessionFactory, actor: Actor, request: ActionRequest
) -> ActionResult:
    """Check one action, do it if everything says yes, and record the result.

    The gateway opens its own sessions, because it must save each step at once.
    If the power fails, the last saved step tells us how far we came:
    "received" means nothing was done, "running" means we do not know.
    """
    action_id = await record_request(session_factory, actor, request)
    if action_id is None:
        return await find_first_result(session_factory, actor, request)
    return await check_and_run(session_factory, action_id, actor, request)


async def check_and_run(
    session_factory: SessionFactory,
    action_id: UUID,
    actor: Actor,
    request: ActionRequest,
) -> ActionResult:
    """Do a saved request if every check says yes.

    This also runs after someone approved the action, so all checks happen again.
    """
    try:
        async with session_factory() as session:
            decision = await check_action(session, action_id, actor, request)
    except Exception:
        logger.exception("Checking action %s failed", action_id)
        decision = Decision(
            ActionStatus.FAILED, "The checks could not be completed. Nothing was done."
        )

    async with session_factory() as session:
        in_time = await save_decision(session, action_id, decision)
        await session.commit()
    if not in_time:
        # The checks took so long that finding.py closed this request already.
        return ActionResult(
            action_id=action_id,
            status=ActionStatus.FAILED,
            reason="The checks took too long. Nothing was done.",
        )

    if decision.status is not ActionStatus.RUNNING:
        return ActionResult(
            action_id=action_id, status=decision.status, reason=decision.reason
        )
    return await run_action(session_factory, request, decision.context)


async def record_request(
    session_factory: SessionFactory, actor: Actor, request: ActionRequest
) -> UUID | None:
    """Save the request first. Return None if this key was used before."""
    new_row = (
        insert(ActionRecord)
        .values(
            id=uuid4(),
            **describe_request(actor, request),
            status=ActionStatus.RECEIVED,
            correlation_id=current_correlation_id(),
        )
        # If two retries arrive at the same moment, PostgreSQL lets one win. The
        # other one gets no row back, instead of an error.
        .on_conflict_do_nothing(index_elements=[ActionRecord.key])
        .returning(ActionRecord.id)
    )
    async with session_factory() as session:
        action_id = await session.scalar(new_row)
        await session.commit()
    return action_id


async def find_first_result(
    session_factory: SessionFactory, actor: Actor, request: ActionRequest
) -> ActionResult:
    """Answer a retry with what happened the first time. Nothing runs again."""
    async with session_factory() as session:
        record = (
            await session.scalars(
                select(ActionRecord).where(ActionRecord.key == request.key)
            )
        ).one()

    # The same key must mean the same wish by the same actor. Otherwise someone
    # could be told "confirmed" about something that was never done.
    for name, value in describe_request(actor, request).items():
        if getattr(record, name) != value:
            raise ConflictError("This key was already used for another request.")

    reason = record.reason
    if record.status in UNFINISHED:
        reason = "This is still being done. Do not say that it is finished."
    return ActionResult(
        action_id=record.id,
        status=record.status,
        reason=reason,
        result_ref=record.result_ref,
        replayed=True,
    )


def describe_request(actor: Actor, request: ActionRequest) -> dict[str, object]:
    """The columns that say who asked for what."""
    is_staff = isinstance(actor, StaffActor)
    return {
        **request.model_dump(),
        "staff_id": actor.user_id if is_staff else None,
        "agent": None if is_staff else actor.agent.value,
        "asked_by": [] if is_staff else [agent.value for agent in actor.asked_by],
    }


async def run_action(
    session_factory: SessionFactory, request: ActionRequest, context: ActionContext
) -> ActionResult:
    """Do the work. The change and its result are saved in one commit."""
    definition = REGISTERED_ACTIONS[request.action]
    action_id = context.action_id
    try:
        async with (
            asyncio.timeout(definition.timeout_seconds),
            session_factory() as session,
        ):
            result_ref = await definition.run(replace(context, session=session))
            result = ActionResult(
                action_id=action_id,
                status=ActionStatus.CONFIRMED,
                result_ref=result_ref,
            )
            if not await save_result(session, result):
                raise RuntimeError("This action was closed while it was running")
            await session.commit()
            return result
    except (ConflictError, NotAllowedError) as error:
        # The module refused, so we know that nothing was done.
        result = ActionResult(
            action_id=action_id, status=ActionStatus.FAILED, reason=str(error)
        )
    except Exception:
        # For example, a calendar did not answer in time. It may have saved the
        # visit, so trying again could book it twice.
        logger.exception("The outcome of action %s is unknown", action_id)
        result = ActionResult(
            action_id=action_id,
            status=ActionStatus.OUTCOME_UNKNOWN,
            reason="We do not know if this was done. A person must check first.",
        )

    async with session_factory() as session:
        saved = await save_result(session, result)
        if saved and result.status is ActionStatus.OUTCOME_UNKNOWN:
            # In the same commit, so an unknown result always reaches a person.
            session.add(
                ExceptionCase(action_id=action_id, kind=ExceptionKind.OUTCOME_UNKNOWN)
            )
        await session.commit()
    return result


async def save_decision(
    session: AsyncSession, action_id: UUID, decision: Decision
) -> bool:
    """Return False if the request is not open any more. Then nothing may run."""
    rules = decision.context.rules if decision.context else None
    is_finished = decision.status in (ActionStatus.REJECTED, ActionStatus.FAILED)
    saved_id = await session.scalar(
        update(ActionRecord)
        .where(
            ActionRecord.id == action_id, ActionRecord.status == ActionStatus.RECEIVED
        )
        .values(
            status=decision.status,
            reason=decision.reason,
            rules_version=rules.version if rules else None,
            grant_id=decision.grant_id,
            finished_at=func.now() if is_finished else None,
        )
        .returning(ActionRecord.id)
    )
    if saved_id is None:
        return False
    if decision.status is ActionStatus.NEEDS_APPROVAL:
        session.add(
            ApprovalRequest(action_id=action_id, expires_at=decision.expires_at)
        )
    return True


async def save_result(session: AsyncSession, result: ActionResult) -> bool:
    """Return False if the action is not running any more."""
    saved_id = await session.scalar(
        update(ActionRecord)
        .where(
            ActionRecord.id == result.action_id,
            ActionRecord.status == ActionStatus.RUNNING,
        )
        .values(
            status=result.status,
            reason=result.reason,
            result_ref=result.result_ref,
            finished_at=func.now(),
        )
        .returning(ActionRecord.id)
    )
    return saved_id is not None
