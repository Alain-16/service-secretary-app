from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Response, status

from backend.platform.database import DatabaseSession
from backend.platform.identity.logins import LOGIN_LIFETIME, find_logged_in_user
from backend.platform.identity.models import User

LOGIN_COOKIE = "login_token"

# The value of our cookie, or None if the browser did not send it.
LoginToken = Annotated[str | None, Cookie(alias=LOGIN_COOKIE)]


def set_login_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        LOGIN_COOKIE,
        token,
        max_age=int(LOGIN_LIFETIME.total_seconds()),
        # JavaScript on the page cannot read it, so a malicious script cannot
        # steal it.
        httponly=True,
        # Sent only over an encrypted connection. Browsers make an exception
        # for localhost, so it also works on your computer.
        secure=True,
        # Not sent when another website submits a form to our API.
        samesite="lax",
    )


async def get_current_user(
    session: DatabaseSession, login_token: LoginToken = None
) -> User:
    """Return the logged-in user, or answer 401 (not logged in)."""
    user = await find_logged_in_user(session, login_token) if login_token else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not logged in")
    return user


# Any endpoint that needs a logged-in person writes: user: CurrentUser
CurrentUser = Annotated[User, Depends(get_current_user)]
