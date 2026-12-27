from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import (
    CRITICAL_ACTIONS,
    PermissionLevel,
    find_permission,
    get_live_rules,
)
from backend.control.gateway.definitions import (
    REGISTERED_ACTIONS,
    ActionContext,
    ActionDefinition,
)
from backend.control.gateway.requests import (
    ActionRequest,
    ActionStatus,
    Actor,
    AgentActor,
)
from backend.control.models import ApprovalAnswer, ApprovalRequest
from backend.control.off_switch import is_agent_stopped
from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role

TIME_TO_DECIDE = timedelta(hours=24)


@dataclass(frozen=True)
class Decision:
    """RUNNING means: every check said yes, so go ahead."""

    status: ActionStatus
    reason: str | None = None
    context: ActionContext | None = None
    grant_id: UUID | None = None
    expires_at: datetime | None = None  # only when it waits for approval


async def check_action(
    session: AsyncSession, action_id: UUID, actor: Actor, request: ActionRequest
) -> Decision:
    """Go through the checks in order, and stop at the first no."""
    # Does this action exist? A model may have invented it.
    definition = REGISTERED_ACTIONS.get(request.action)
    if definition is None:
        return reject("This action does not exist.")

    # May this person or agent ask for it at all?
    if not may_ask(actor, definition):
        return reject("You may not ask for this action.")

    # Are the details complete and correct?
    try:
        details = definition.input_type.model_validate(request.input)
    except ValidationError as error:
        return reject(describe_problems(error))

    # Agents work by the owner's rules. Without rules, they do nothing.
    rules = await get_live_rules(session)
    if rules is None and isinstance(actor, AgentActor):
        return reject("The owner has not published any business rules yet.")

    # Does it fit the current situation? Only the module that owns the record
    # knows, so we ask that module (rule G2).
    context = ActionContext(
        session=session,
        action_id=action_id,
        actor=actor,
        target_id=request.target_id,
        expected_version=request.expected_version,
        input=details,
        rules=rules,
    )
    try:
        await definition.check(context)
    except ConflictError as error:
        return reject(str(error), context)

    return await check_who_decides(session, actor, request, context, definition)


async def check_who_decides(
    session: AsyncSession,
    actor: Actor,
    request: ActionRequest,
    context: ActionContext,
    definition: ActionDefinition,
) -> Decision:
    """The last check: go ahead now, or wait for a person?"""
    # Did a person already approve this one? We believe only our own record,
    # never an agent that says "the owner agreed" (rule A7).
    approval = await session.get(ApprovalRequest, context.action_id)
    if approval is not None and approval.answer is ApprovalAnswer.APPROVED:
        return Decision(ActionStatus.RUNNING, context=context)

    if isinstance(actor, AgentActor):
        if await is_agent_stopped(session, *actor.chain):
            return reject("This agent is switched off.", context)
        # Every agent in the chain needs the permission (rule A8). Otherwise an
        # agent could do more by asking a colleague than it may do itself.
        permissions = [
            await find_permission(session, request.action, agent)
            for agent in actor.chain
        ]
        if all(p.level is PermissionLevel.GRANTED for p in permissions):
            return Decision(
                ActionStatus.RUNNING,
                context=context,
                grant_id=permissions[-1].grant_id,
            )
    # Staff do their own work without asking, except for critical actions. When
    # someone who may approve clicks, that click is the approval.
    elif (
        actor.role is Role.OWNER
        or actor.is_approver
        or request.action not in CRITICAL_ACTIONS
    ):
        return Decision(ActionStatus.RUNNING, context=context)

    expires_at = datetime.now(UTC) + TIME_TO_DECIDE
    if definition.find_deadline is not None:
        expires_at = min(expires_at, await definition.find_deadline(context))
    return Decision(
        ActionStatus.NEEDS_APPROVAL,
        expires_at=expires_at,
        reason="This waits for approval. It has not been done.",
        context=context,
    )


def may_ask(actor: Actor, definition: ActionDefinition) -> bool:
    if isinstance(actor, AgentActor):
        return all(agent in definition.agents for agent in actor.chain)
    return actor.role in definition.roles


def reject(reason: str, context: ActionContext | None = None) -> Decision:
    return Decision(ActionStatus.REJECTED, reason=reason, context=context)


def describe_problems(error: ValidationError) -> str:
    """Say which details are wrong or missing, so an agent can ask for them."""
    problems = []
    for problem in error.errors():
        where = ".".join(str(part) for part in problem["loc"]) or "input"
        problems.append(f"{where}: {problem['msg']}")
    return "; ".join(problems)
