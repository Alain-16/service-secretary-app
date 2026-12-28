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
from backend.control.workflows.document_reading import start_reading
from backend.control.workflows.engine import AgentWorker, run_workflow_engine
from backend.control.workflows.timers import SCHEDULES
from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.events.delivery import Consumer, run_event_delivery
from backend.platform.logs import configure_logging
from backend.platform.settings import Settings

logger = logging.getLogger(__name__)

# Every consumer in the system is listed here, so you can see in one place who
# reacts to what.
CONSUMERS: list[Consumer] = [
    Consumer("read-document", DocumentUploaded.event_type, start_reading),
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


async def run_worker() -> None:
    settings = Settings()
    database_url = settings.database_url.get_secret_value()
    engine = create_database_engine(database_url)
    session_factory = create_session_factory(engine)

    # Ctrl+C sends SIGINT, and a server that restarts us sends SIGTERM. Both now
    # mean: finish what you are busy with, then stop.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(stop_signal, stop.set)

    try:
        agent_worker = create_agent_worker(settings, session_factory)
        async with run_workflow_engine(
            database_url, session_factory, SCHEDULES, agent_worker
        ):
            logger.info(
                "Worker started with %d consumers and %d timers",
                len(CONSUMERS),
                len(SCHEDULES),
            )
            await run_event_delivery(session_factory, CONSUMERS, stop)
    finally:
        await engine.dispose()
    logger.info("Worker stopped")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(run_worker())
