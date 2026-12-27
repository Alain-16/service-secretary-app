from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from backend.control.gateway.requests import ActionStatus
from backend.control.models import ActionRecord, ApprovalAnswer
from backend.platform.database import DatabaseSession
from backend.platform.errors import NotAllowedError
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.models import Role

HISTORY_ROLES = {Role.OWNER, Role.ADMINISTRATOR}


async def check_may_read_history(user: CurrentUser) -> None:
    if user.role not in HISTORY_ROLES:
        raise NotAllowedError("Only owners and administrators can see the history.")


# There is no address to send any action you like. Staff use the address of each
# module, such as "book a visit", and that address asks the gateway.
router = APIRouter(
    prefix="/actions",
    tags=["actions"],
    dependencies=[Depends(check_may_read_history)],
)


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    expires_at: datetime
    answer: ApprovalAnswer | None
    decided_by: UUID | None
    decided_at: datetime | None
    note: str | None


class ActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    staff_id: UUID | None
    agent: str | None
    asked_by: list[str]  # the agents that asked this agent for help
    action: str
    target_id: UUID | None
    input: dict[str, Any]
    status: ActionStatus
    reason: str | None
    result_ref: str | None
    rules_version: int | None
    grant_id: UUID | None
    correlation_id: UUID
    created_at: datetime
    finished_at: datetime | None
    approval: ApprovalResponse | None


@router.get("", response_model=list[ActionResponse])
async def show_history(
    session: DatabaseSession,
    status: ActionStatus | None = None,
    # To see older ones, send the created_at of the last action you received.
    before: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ActionRecord]:
    """Show the newest actions first."""
    query = select(ActionRecord).order_by(ActionRecord.created_at.desc()).limit(limit)
    if status is not None:
        query = query.where(ActionRecord.status == status)
    if before is not None:
        query = query.where(ActionRecord.created_at < before)
    return list(await session.scalars(query))
