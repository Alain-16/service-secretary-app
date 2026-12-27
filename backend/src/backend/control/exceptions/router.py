"""API addresses for the problems that need a person."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from backend.business_setup.contract import AgentName
from backend.control.exceptions.cases import (
    close_case,
    count_failed_runs,
    find_active_taker,
    list_closed,
    list_open,
    take,
)
from backend.control.history_router import ActionResponse, check_may_read_history
from backend.control.models import (
    ExceptionCase,
    ExceptionKind,
    FailureKind,
    Resolution,
)
from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.staff import find_responsible_person

router = APIRouter(
    prefix="/exceptions",
    tags=["exceptions"],
    dependencies=[Depends(check_may_read_history)],
)

# What the person reads: what happened, and what to do now.
EXPLANATIONS = {
    ExceptionKind.OUTCOME_UNKNOWN: (
        "We do not know if this was done. Look in the calendar or the other tool,"
        " and then close this with what you found."
    ),
    ExceptionKind.APPROVAL_EXPIRED: (
        "Nobody approved this in time, so it was not done. Contact the customer if"
        " they are still waiting."
    ),
    ExceptionKind.NEVER_STARTED: (
        "The system stopped before this began, so it was not done. If it is still"
        " needed, ask for it again."
    ),
}

FAILURE_EXPLANATIONS = {
    FailureKind.SWITCHED_OFF: (
        "Someone asked this agent for work while it was switched off. Do the work"
        " yourself, or restart the agent."
    ),
    FailureKind.LIMIT_REACHED: (
        "The agent needed too many steps, too much time or too much money for one"
        " task, so we stopped it. If this happens often, contact support."
    ),
    FailureKind.MODEL_UNAVAILABLE: (
        "The company that runs the AI model did not answer. This often solves"
        " itself. If not, check the account and its payment."
    ),
    FailureKind.BAD_ANSWER: (
        "The AI model gave an answer that we could not use, twice. If this happens"
        " often, contact support."
    ),
    FailureKind.BROKEN: ("Something in the system itself is broken. Contact support."),
    FailureKind.INTERRUPTED: (
        "The system stopped while the agent was working. Check in the history of"
        " actions what was already done."
    ),
}


async def check_case_exists(case_id: UUID, session: DatabaseSession) -> UUID:
    """Return the ID from the address, or answer 404."""
    if await session.get(ExceptionCase, case_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown exception")
    return case_id


CaseId = Annotated[UUID, Depends(check_case_exists)]


class OpenException(BaseModel):
    id: UUID
    kind: ExceptionKind
    is_urgent: bool
    explanation: str
    # The person who took it. If nobody did, the person the system reports to.
    responsible_id: UUID | None
    is_taken: bool
    created_at: datetime
    # The subject: one action, or one problem of an agent.
    action: ActionResponse | None
    agent: AgentName | None
    failure: FailureKind | None
    failed_runs: int
    last_failed_at: datetime | None


class ClosedException(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: ExceptionKind
    resolution: Resolution
    note: str
    created_at: datetime
    closed_by: UUID
    closed_at: datetime
    action: ActionResponse | None
    agent: AgentName | None
    failure: FailureKind | None


class CloseRequest(BaseModel):
    # Removes spaces around the note, so a note of only spaces is refused.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    resolution: Resolution
    note: str = Field(min_length=1, max_length=1000)
    # Only for an unknown result: what did you find?
    action_was_done: bool | None = None


@router.get("")
async def show_open(session: DatabaseSession) -> list[OpenException]:
    """Show everything that needs a person now, the most urgent first."""
    cases = await list_open(session)
    contact = await find_responsible_person(session)
    failed_runs = await count_failed_runs(session, cases)
    answer = []
    for case in cases:
        taker = find_active_taker(case)
        responsible = taker or contact
        failed = failed_runs.get(case.id)
        answer.append(
            OpenException(
                id=case.id,
                kind=case.kind,
                is_urgent=case.kind is ExceptionKind.OUTCOME_UNKNOWN,
                explanation=explain(case),
                responsible_id=responsible.id if responsible else None,
                is_taken=taker is not None,
                created_at=case.created_at,
                action=(
                    ActionResponse.model_validate(case.action) if case.action else None
                ),
                agent=case.agent,
                failure=case.failure,
                failed_runs=failed.count if failed else 0,
                last_failed_at=failed.last_at if failed else None,
            )
        )
    return answer


def explain(case: ExceptionCase) -> str:
    if case.failure is not None:
        return FAILURE_EXPLANATIONS[case.failure]
    return EXPLANATIONS[case.kind]


@router.get("/closed", response_model=list[ClosedException])
async def show_closed(session: DatabaseSession) -> list[ExceptionCase]:
    return await list_closed(session)


@router.post("/{case_id}/take", status_code=status.HTTP_204_NO_CONTENT)
async def take_exception(
    case_id: CaseId, user: CurrentUser, session: DatabaseSession
) -> None:
    await take(session, user, case_id)


@router.post("/{case_id}/close", status_code=status.HTTP_204_NO_CONTENT)
async def close_exception(
    case_id: CaseId,
    details: CloseRequest,
    user: CurrentUser,
    session: DatabaseSession,
) -> None:
    await close_case(
        session,
        user,
        case_id,
        details.resolution,
        details.note,
        details.action_was_done,
    )
