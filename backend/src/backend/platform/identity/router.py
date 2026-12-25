"""API addresses for logging in, logging out, passwords and "who am I"."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, EmailStr, Field

from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import (
    LOGIN_COOKIE,
    CurrentUser,
    LoginToken,
    set_login_cookie,
)
from backend.platform.identity.logins import end_login, log_in_with_password
from backend.platform.identity.models import Role, User
from backend.platform.identity.password_links import set_password_with_link
from backend.platform.identity.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
)

router = APIRouter(prefix="/auth", tags=["login"])


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)


class SetPasswordRequest(BaseModel):
    token: str
    password: str = Field(
        min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH
    )


class UserResponse(BaseModel):
    """What the browser may know about a user. Never the password hash."""

    id: UUID
    email: str
    full_name: str
    role: Role


@router.post("/login", status_code=status.HTTP_204_NO_CONTENT)
async def log_in(
    details: LoginRequest, response: Response, session: DatabaseSession
) -> None:
    token = await log_in_with_password(session, details.email, details.password)
    if token is None:
        # One message for every reason. Saying "unknown email" or "account
        # locked" would tell an attacker which emails have an account.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Wrong email or password. After several wrong attempts, "
            "wait 15 minutes before trying again.",
        )
    set_login_cookie(response, token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def log_out(
    response: Response, session: DatabaseSession, login_token: LoginToken = None
) -> None:
    if login_token:
        await end_login(session, login_token)
    response.delete_cookie(LOGIN_COOKIE, httponly=True, secure=True, samesite="lax")


# No login is needed here: the secret token proves who the person is.
@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def set_password(details: SetPasswordRequest, session: DatabaseSession) -> None:
    if not await set_password_with_link(session, details.token, details.password):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This link was already used or has expired. Ask for a new one.",
        )


# response_model makes FastAPI keep only the fields listed in UserResponse.
@router.get("/me", response_model=UserResponse)
async def show_current_user(user: CurrentUser) -> User:
    return user
