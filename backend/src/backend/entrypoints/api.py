"""Starts the API process and connects its parts."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from backend.assistant.harness.models import create_text_model
from backend.business_setup.characters_router import router as characters_router
from backend.business_setup.documents_router import router as documents_router
from backend.business_setup.permissions_router import router as permissions_router
from backend.business_setup.router import router as rulebook_router
from backend.business_setup.transfer_numbers_router import (
    router as transfer_numbers_router,
)
from backend.channels.router import router as channels_router
from backend.control.approvals.router import router as approvals_router
from backend.control.exceptions.router import router as exceptions_router
from backend.control.history_router import router as history_router
from backend.control.off_switch_router import router as off_switch_router
from backend.control.runs.router import router as runs_router
from backend.entrypoints.booking_action import register_booking
from backend.entrypoints.request_log import RequestLog
from backend.entrypoints.text_messages import register_texting
from backend.integrations.google_calendar.calendar import create_google_calendar
from backend.operations.scheduling.booking_router import router as booking_router
from backend.operations.scheduling.ports import CalendarUnavailableError
from backend.operations.scheduling.router import router as teams_router
from backend.platform.database import (
    create_database_engine,
    create_session_factory,
    is_database_reachable,
)
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.google import create_google_client
from backend.platform.identity.google import router as google_router
from backend.platform.identity.router import router as login_router
from backend.platform.identity.staff_router import router as staff_router
from backend.platform.logs import configure_logging
from backend.platform.settings import Settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = Settings()
    app.state.engine = create_database_engine(settings.database_url.get_secret_value())
    app.state.session_factory = create_session_factory(app.state.engine)
    app.state.settings = settings
    app.state.google = create_google_client(settings)
    app.state.text_model = (
        create_text_model(settings) if settings.openai_api_key else None
    )
    key_file = settings.google_calendar_key
    calendar = create_google_calendar(key_file) if key_file else None
    app.state.calendar = calendar
    if calendar is not None:
        register_booking(calendar)
    # The owner can approve a confirmation here.
    register_texting(settings)

    yield

    if calendar is not None:
        await calendar.close()
    await app.state.engine.dispose()


app = FastAPI(title="Service Secretary API", lifespan=lifespan)

# Adds the addresses from router.py to the application.
app.include_router(login_router)
app.include_router(google_router)
app.include_router(staff_router)
app.include_router(rulebook_router)
app.include_router(documents_router)
app.include_router(permissions_router)
app.include_router(characters_router)
app.include_router(transfer_numbers_router)
app.include_router(history_router)
app.include_router(approvals_router)
app.include_router(exceptions_router)
app.include_router(off_switch_router)
app.include_router(runs_router)
app.include_router(channels_router)
app.include_router(teams_router)
app.include_router(booking_router)

# Remembers, for 10 minutes, which Google login someone started.
app.add_middleware(
    SessionMiddleware,
    secret_key=secrets.token_urlsafe(32),
    session_cookie="google_login",
    max_age=600,
    path="/auth/google",
    https_only=True,
)
# Added last, so it is the outermost layer and sees every request.
app.add_middleware(RequestLog)


# When any part of the app raises one of these errors, FastAPI calls the matching
# function to build the answer. So the endpoints do not each have to catch them.
@app.exception_handler(NotAllowedError)
async def answer_not_allowed(request: Request, error: NotAllowedError) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status.HTTP_403_FORBIDDEN)


@app.exception_handler(ConflictError)
async def answer_conflict(request: Request, error: ConflictError) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status.HTTP_409_CONFLICT)


@app.exception_handler(CalendarUnavailableError)
async def answer_no_calendar(
    request: Request, error: CalendarUnavailableError
) -> JSONResponse:
    return JSONResponse(
        {"detail": "The calendar does not answer. The log says why"},
        status.HTTP_503_SERVICE_UNAVAILABLE,
    )


@app.get("/health")
async def check_health(request: Request, response: Response) -> dict[str, str]:
    """Report whether the app can do its job right now."""
    if await is_database_reachable(request.app.state.engine):
        return {"status": "ok"}

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "unavailable"}
