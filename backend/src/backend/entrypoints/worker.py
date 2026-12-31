"""Starts the worker process: python -m backend.entrypoints.worker"""

import asyncio
import logging
import signal
from functools import partial

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.harness.models import create_text_model
from backend.assistant.harness.subagents import work_for_workflow
from backend.assistant.subagents.document_reader import DOCUMENT_READER
from backend.assistant.subagents.picture_reader import PICTURE_READER
from backend.business_setup.events import DocumentUploaded
from backend.channels.after_call import summarize_call
from backend.channels.events import CallEnded, TextReceived
from backend.channels.messaging.answering import TextDesk
from backend.control.workflows.call_summary import start_summary
from backend.control.workflows.document_reading import start_reading
from backend.control.workflows.engine import (
    AgentWorker,
    CallSummarizer,
    run_workflow_engine,
)
from backend.control.workflows.texting import start_answer, start_confirmation
from backend.control.workflows.timers import SCHEDULES
from backend.entrypoints.booking_action import register_booking
from backend.entrypoints.text_messages import register_texting
from backend.integrations.google_calendar.calendar import create_google_calendar
from backend.operations.scheduling.events import (
    AppointmentCancelled,
    AppointmentConfirmed,
)
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.events.delivery import Consumer, run_event_delivery
from backend.platform.logs import configure_logging
from backend.platform.settings import Settings

logger = logging.getLogger(__name__)

# Every consumer in the system is listed here, so you can see in one place who
# reacts to what.
CONSUMERS: list[Consumer] = [
    Consumer("read-document", DocumentUploaded.event_type, start_reading),
    Consumer("summarize-call", CallEnded.event_type, start_summary),
    Consumer("answer-text", TextReceived.event_type, start_answer),
    Consumer("confirm-visit", AppointmentConfirmed.event_type, start_confirmation),
    Consumer("confirm-cancel", AppointmentCancelled.event_type, start_confirmation),
]

# Every agent that works in the background.
AGENTS = {agent.name: agent for agent in (PICTURE_READER, DOCUMENT_READER)}


def create_agent_worker(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> AgentWorker | None:
    if settings.openai_api_key is None:
        logger.warning("No OPENAI_API_KEY, so no agent can work in the background")
        return None
    # partial fills in the first three details. The workflow gives the others.
    return partial(
        work_for_workflow, AGENTS, create_text_model(settings), session_factory
    )


def create_call_summarizer(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> CallSummarizer | None:
    if settings.openai_api_key is None:
        return None
    return partial(summarize_call, session_factory, create_text_model(settings))


def create_text_desk(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> TextDesk | None:
    sender = register_texting(settings)
    if sender is None or settings.openai_api_key is None:
        logger.warning("No TWILIO_PHONE_NUMBER, so we answer no text messages")
        return None
    return TextDesk(session_factory, create_text_model(settings), sender)


async def run_worker() -> None:
    settings = Settings()
    database_url = settings.database_url.get_secret_value()
    engine = create_database_engine(database_url)
    session_factory = create_session_factory(engine)

    # The receptionist books visits for customers who write a text message.
    key_file = settings.google_calendar_key
    calendar = create_google_calendar(key_file) if key_file else None
    if calendar is not None:
        register_booking(calendar)

    # Ctrl+C sends SIGINT, and a server that restarts us sends SIGTERM. Both now
    # mean: finish what you are busy with, then stop.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(stop_signal, stop.set)

    try:
        async with run_workflow_engine(
            database_url,
            session_factory,
            SCHEDULES,
            create_agent_worker(settings, session_factory),
            create_call_summarizer(settings, session_factory),
            create_text_desk(settings, session_factory),
        ):
            logger.info(
                "Worker started with %d consumers and %d timers",
                len(CONSUMERS),
                len(SCHEDULES),
            )
            await run_event_delivery(session_factory, CONSUMERS, stop)
    finally:
        if calendar is not None:
            await calendar.close()
        await engine.dispose()
    logger.info("Worker stopped")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(run_worker())
