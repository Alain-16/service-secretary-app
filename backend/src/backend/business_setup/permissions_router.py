"""API addresses for what the agents may do by themselves."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from backend.business_setup.actions import (
    CRITICAL_ACTIONS,
    GRANTABLE_ACTIONS,
    Action,
    AgentName,
)
from backend.business_setup.models import ActionPermission
from backend.business_setup.permissions import grant, list_permissions, revoke
from backend.business_setup.router import Editor, get_editor
from backend.platform.database import DatabaseSession

# Owners and administrators may look. Only an owner may change something, and
# permissions.py checks that.
router = APIRouter(
    prefix="/permissions", tags=["permissions"], dependencies=[Depends(get_editor)]
)


async def get_action_permission(
    permission_id: UUID, session: DatabaseSession
) -> ActionPermission:
    """Find the permission whose ID is in the address, or answer 404."""
    permission = await session.get(ActionPermission, permission_id)
    if permission is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown permission")
    return permission


class GrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    # Required, so nobody allows every agent by forgetting it. null means every.
    agent: AgentName | None


class PermissionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    action: str
    agent: str | None
    granted_by: UUID
    granted_at: datetime
    revoked_by: UUID | None
    revoked_at: datetime | None


class ActionOverview(BaseModel):
    """One action. Without a permission, the agents ask first."""

    action: Action
    description: str
    is_critical: bool
    permissions: list[PermissionResponse]


@router.get("")
async def show_actions(session: DatabaseSession) -> list[ActionOverview]:
    """Show every action, and which agents may do it now."""
    active = [p for p in await list_permissions(session) if p.revoked_at is None]
    return [
        ActionOverview(
            action=action,
            description=description,
            is_critical=action in CRITICAL_ACTIONS,
            permissions=[
                PermissionResponse.model_validate(permission)
                for permission in active
                if permission.action == action
            ],
        )
        for action, description in (GRANTABLE_ACTIONS | CRITICAL_ACTIONS).items()
    ]


@router.get("/history", response_model=list[PermissionResponse])
async def show_history(session: DatabaseSession) -> list[ActionPermission]:
    return await list_permissions(session)


@router.post("", response_model=PermissionResponse, status_code=status.HTTP_201_CREATED)
async def grant_permission(
    details: GrantRequest, editor: Editor, session: DatabaseSession
) -> ActionPermission:
    return await grant(session, editor, details.action, details.agent)


@router.delete("/{permission_id}", status_code=status.HTTP_204_NO_CONTENT)
async def take_back_permission(
    permission: Annotated[ActionPermission, Depends(get_action_permission)],
    editor: Editor,
    session: DatabaseSession,
) -> None:
    await revoke(session, editor, permission)
