import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from dbos import DBOS, DBOSConfig, ScheduleInput
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

SessionFactory = async_sessionmaker[AsyncSession]

# Do not change this. DBOS only continues unfinished work that has the same
# version. Without a fixed one, it makes up a new version after every code
# change, and the work that was waiting would never be finished.
WORKFLOW_VERSION = "1"

SECONDS_TO_FINISH = 20

_session_factory: SessionFactory | None = None


def open_session() -> AsyncSession:
    if _session_factory is None:
        raise RuntimeError("The workflow engine is not running")
    return _session_factory()


@asynccontextmanager
async def run_workflow_engine(
    database_url: str,
    session_factory: SessionFactory,
    schedules: Sequence[ScheduleInput],
) -> AsyncIterator[None]:

    global _session_factory
    _session_factory = session_factory

    config: DBOSConfig = {
        "name": "service-secretary",
        "system_database_url": database_url,
        "application_version": WORKFLOW_VERSION,
    }
    DBOS(config=config)
    send_logs_through_our_formatter()
    try:
        DBOS.launch()
        await remove_old_schedules(schedules)
        await DBOS.apply_schedules_async(list(schedules))
        yield
    finally:
        await asyncio.to_thread(
            DBOS.destroy, workflow_completion_timeout_sec=SECONDS_TO_FINISH
        )
        _session_factory = None


async def remove_old_schedules(schedules: Sequence[ScheduleInput]) -> None:
    """DBOS remembers schedules, so delete the ones that we removed from the code."""
    wanted = {schedule["schedule_name"] for schedule in schedules}
    for saved in await DBOS.list_schedules_async():
        if saved["schedule_name"] not in wanted:
            await DBOS.delete_schedule_async(saved["schedule_name"])


def send_logs_through_our_formatter() -> None:
    """DBOS brings its own log settings, which do not hide private data."""
    dbos_logger = logging.getLogger("dbos")
    dbos_logger.handlers.clear()
    dbos_logger.propagate = True
