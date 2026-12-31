"""Starts the voice process, which answers phone calls and receives text messages.

How to run it: uv run uvicorn backend.entrypoints.voice:app --port 8001

It is separate from the API. So a restart of the API, or a slow request there, never
disturbs somebody who is on the phone.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.assistant.harness.models import create_voice_model
from backend.business_setup.contract import Action
from backend.channels.after_call import end_lost_calls
from backend.channels.messaging.router import router as texts_router
from backend.channels.voice.router import ExpectedCalls, router
from backend.channels.voice.transfer import CallTransferrer
from backend.channels.voice.twilio_line import create_twilio_client
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.entrypoints.booking_action import register_booking
from backend.entrypoints.request_log import RequestLog
from backend.integrations.google_calendar.calendar import create_google_calendar
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.logs import configure_logging
from backend.platform.settings import Settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = Settings()
    needed = (
        settings.voice_url,
        settings.twilio_account_sid,
        settings.twilio_auth_token,
    )
    if None in needed:
        raise RuntimeError(
            "Set VOICE_URL, TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env first"
        )
    app.state.settings = settings
    app.state.voice_model = create_voice_model(settings)
    app.state.expected_calls = ExpectedCalls()
    app.state.twilio = create_twilio_client(settings)
    transferrer = CallTransferrer(app.state.twilio, settings.voice_url.rstrip("/"))
    REGISTERED_ACTIONS[Action.TRANSFER_CALL] = transferrer.create_action()
    key_file = settings.google_calendar_key
    calendar = create_google_calendar(key_file) if key_file else None
    if calendar is not None:
        register_booking(calendar)
    engine = create_database_engine(settings.database_url.get_secret_value())
    app.state.session_factory = create_session_factory(engine)
    async with app.state.session_factory() as session:
        await end_lost_calls(session)

    yield

    if calendar is not None:
        await calendar.close()
    await engine.dispose()


# Only Twilio uses this process, so it has no page with documentation, and it refuses
# requests that are larger than Twilio ever sends.
app = FastAPI(lifespan=lifespan, openapi_url=None, max_body_size=100_000)
app.include_router(router)
app.include_router(texts_router)
app.add_middleware(RequestLog)
