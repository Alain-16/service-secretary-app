"""API addresses for the actions that wait for a person."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from backend.business_setup.contract import CRITICAL_ACTIONS, GRANTABLE_ACTIONS
from backend.control.approvals.decisions import approve, decline, list_waiting
from backend.control.gateway.requests import ActionResult
from backend.control.history_router import ActionResponse, check_may_read_history
from backend.control.models import ActionRecord
from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import CurrentUser

# Owners and administrators may look. Only an owner or the chosen approver may
# decide, and decisions.py checks that.
router = APIRouter(
    prefix="/approvals",
    tags=["approvals"],
    dependencies=[Depends(check_may_read_history)],
)


async def check_action_exists(action_id: UUID, session: DatabaseSession) -> UUID:
    """Return the ID from the address, or answer 404."""
    if await session.get(ActionRecord, action_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown action")
    return action_id


ActionId = Annotated[UUID, Depends(check_action_exists)]


class WaitingAction(ActionResponse):
    description: str
    is_critical: bool


class DeclineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=1000)


@router.get("")
async def show_waiting(session: DatabaseSession) -> list[WaitingAction]:
    """Show exactly what each waiting action would do."""
    descriptions = GRANTABLE_ACTIONS | CRITICAL_ACTIONS
    return [
        WaitingAction(
            **ActionResponse.model_validate(record).model_dump(),
            description=descriptions[record.action],
            is_critical=record.action in CRITICAL_ACTIONS,
        )
        for record in await list_waiting(session)
    ]


@router.post("/{action_id}/approve")
async def approve_action(
    action_id: ActionId, user: CurrentUser, request: Request
) -> ActionResult:
    """Approve it and do it. Read the status: a check can still say no."""
    return await approve(request.app.state.session_factory, user, action_id)


@router.post("/{action_id}/decline", status_code=status.HTTP_204_NO_CONTENT)
async def decline_action(
    action_id: ActionId,
    details: DeclineRequest,
    user: CurrentUser,
    session: DatabaseSession,
) -> None:
    await decline(session, user, action_id, details.note)
