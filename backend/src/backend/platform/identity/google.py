import logging
from typing import Annotated

import httpx2
from authlib.integrations.starlette_client import (
    OAuth,
    OAuthError,
    StarletteOAuth2App,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse

from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import set_login_cookie
from backend.platform.identity.logins import log_in_with_google
from backend.platform.settings import Settings

logger = logging.getLogger(__name__)

# Google publishes its own addresses and public keys here. Authlib reads them,
# so we do not have to copy them into our code.
GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"

# Where people land after logging in. Change it when the Today screen exists.
AFTER_LOGIN_PATH = "/auth/me"

router = APIRouter(prefix="/auth/google", tags=["login"])


def create_google_client(settings: Settings) -> StarletteOAuth2App | None:
    """Prepare the connection to Google, or None if it is not configured."""
    if settings.google_client_id is None or settings.google_client_secret is None:
        return None
    return OAuth().register(
        name="google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        server_metadata_url=GOOGLE_METADATA_URL,
        client_kwargs={
            # We ask only who the person is. This gives no access to their
            # calendar, email or files.
            "scope": "openid email",
            # PKCE: an extra one-time secret, so that a stolen reply from
            # Google cannot be used by anyone else.
            "code_challenge_method": "S256",
        },
    )


def get_google_client(request: Request) -> StarletteOAuth2App:
    google = request.app.state.google
    if google is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Google login is not set up")
    return google


GoogleClient = Annotated[StarletteOAuth2App, Depends(get_google_client)]


def google_unreachable(error: httpx2.HTTPError) -> HTTPException:
    """Log the real problem and build a clear answer for the person."""
    logger.warning("Google is not reachable: %r", error)
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Google cannot be reached right now. Start the Google login again.",
    )


@router.get("")
async def go_to_google(request: Request, google: GoogleClient) -> RedirectResponse:
    """Step 1: send the browser to Google's login page."""
    # The return address comes from our settings, not from the request, because
    # a visitor can fake parts of a request.
    return_url = f"{request.app.state.settings.public_url}/auth/google/callback"
    # select_account lets people choose when they have several Google accounts.
    try:
        return await google.authorize_redirect(
            request, return_url, prompt="select_account"
        )
    except httpx2.HTTPError as error:
        raise google_unreachable(error) from error


@router.get("/callback")
async def return_from_google(
    request: Request, google: GoogleClient, session: DatabaseSession
) -> RedirectResponse:
    """Step 2: Google sends the browser back here with a one-time code."""
    try:
        # Exchanges the code for the person's details. Authlib also checks that
        # the reply is really from Google and belongs to the login we started.
        reply = await google.authorize_access_token(request)
    except OAuthError as error:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Google login was not completed"
        ) from error
    except httpx2.HTTPError as error:
        raise google_unreachable(error) from error

    person = reply["userinfo"]
    token = None
    # Only trust an email that Google has checked.
    if person.get("email_verified") is True:
        token = await log_in_with_google(session, person["sub"], person["email"])
    if token is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "This Google account has not been invited"
        )

    response = RedirectResponse(AFTER_LOGIN_PATH, status.HTTP_303_SEE_OTHER)
    set_login_cookie(response, token)
    return response
