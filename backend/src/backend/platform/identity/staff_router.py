"""API addresses for managing staff: list, invite, change, new password link."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.models import Role, User
from backend.platform.identity.password_links import create_password_link
from backend.platform.identity.staff import (
    change_staff_member,
    check_may_change,
    check_may_manage,
    choose_approver,
    list_staff,
)
from backend.platform.identity.users import create_user


async def get_manager(user: CurrentUser) -> User:
    """Return the logged-in user, but only if they may manage staff."""
    check_may_manage(user, Role.READ_ONLY)
    return user


async def get_staff_member(user_id: UUID, session: DatabaseSession) -> User:
    """Find the person whose ID is in the address, or answer 404."""
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown staff member")
    return user


Manager = Annotated[User, Depends(get_manager)]
StaffMember = Annotated[User, Depends(get_staff_member)]

# dependencies=[...] runs get_manager before EVERY address in this file. So a
# new address added later is protected, even if someone forgets about it.
router = APIRouter(prefix="/staff", tags=["staff"], dependencies=[Depends(get_manager)])


class InviteRequest(BaseModel):
    # Removes spaces around the values, so a name of only spaces is refused.
    model_config = ConfigDict(str_strip_whitespace=True)

    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    role: Role


class ChangeRequest(BaseModel):
    """Send only what should change."""

    role: Role | None = None
    is_active: bool | None = None


class ApproverRequest(BaseModel):
    # Required, so nobody removes the approver by forgetting it. null means none.
    user_id: UUID | None


class StaffResponse(BaseModel):
    id: UUID
    email: str
    full_name: str
    role: Role
    is_active: bool
    is_approver: bool


class PasswordLinkResponse(BaseModel):
    """The link is shown only once, because we store it scrambled."""

    user_id: UUID
    password_link: str


@router.get("", response_model=list[StaffResponse])
async def show_staff(session: DatabaseSession) -> list[User]:
    return await list_staff(session)


@router.post("", status_code=status.HTTP_201_CREATED)
async def invite(
    details: InviteRequest, request: Request, manager: Manager, session: DatabaseSession
) -> PasswordLinkResponse:
    """Add a person. Give them the link, or tell them to log in with Google."""
    check_may_manage(manager, details.role)
    user = await create_user(session, details.email, details.full_name, details.role)
    link = await create_password_link(
        session, user, request.app.state.settings.public_url
    )
    return PasswordLinkResponse(user_id=user.id, password_link=link)


@router.put("/approver", status_code=status.HTTP_204_NO_CONTENT)
async def change_approver(
    details: ApproverRequest, manager: Manager, session: DatabaseSession
) -> None:
    """Choose the administrator who may approve waiting actions."""
    chosen = None
    if details.user_id is not None:
        chosen = await get_staff_member(details.user_id, session)
    await choose_approver(session, manager, chosen)


@router.patch("/{user_id}", response_model=StaffResponse)
async def change(
    details: ChangeRequest,
    manager: Manager,
    staff_member: StaffMember,
    session: DatabaseSession,
) -> User:
    await change_staff_member(
        session, manager, staff_member, details.role, details.is_active
    )
    return staff_member


@router.post("/{user_id}/password-link")
async def renew_password_link(
    request: Request,
    manager: Manager,
    staff_member: StaffMember,
    session: DatabaseSession,
) -> PasswordLinkResponse:
    """For an expired invitation or a forgotten password."""
    check_may_change(manager, staff_member)
    link = await create_password_link(
        session, staff_member, request.app.state.settings.public_url
    )
    return PasswordLinkResponse(user_id=staff_member.id, password_link=link)
