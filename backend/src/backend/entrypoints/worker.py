"""Starts the worker process: python -m backend.entrypoints.worker"""

import asyncio
import logging
import signal

from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.events.delivery import Consumer, run_event_delivery
from backend.platform.settings import Settings

logger = logging.getLogger(__name__)

# Every consumer in the system is listed here, so you can see in one place who
# reacts to what. The list is empty until the first module needs an event.
CONSUMERS: list[Consumer] = []


async def run_worker() -> None:
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())

    # Ctrl+C sends SIGINT, and a server that restarts us sends SIGTERM. Both now
    # mean: finish the delivery you are busy with, then stop.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(stop_signal, stop.set)

    logger.info("Worker started with %d consumers", len(CONSUMERS))
    try:
        await run_event_delivery(create_session_factory(engine), CONSUMERS, stop)
    finally:
        await engine.dispose()
    logger.info("Worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(run_worker())
