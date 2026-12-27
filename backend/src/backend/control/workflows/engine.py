import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from dbos import DBOS, DBOSConfig, ScheduleInput
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.business_setup.contract import AgentName
from backend.control.runs.records import AgentAnswer

SessionFactory = async_sessionmaker[AsyncSession]

# Runs an agent. It receives the agent's name, the request and the work_id. This
# area may not import the agents, so the worker process gives us this function.
AgentWorker = Callable[[AgentName, dict[str, Any], str], Awaitable[AgentAnswer]]

# Do not change this. DBOS only continues unfinished work that has the same
# version. Without a fixed one, it makes up a new version after every code
# change, and the work that was waiting would never be finished.
WORKFLOW_VERSION = "1"

SECONDS_TO_FINISH = 20

_session_factory: SessionFactory | None = None
_agent_worker: AgentWorker | None = None


def open_session() -> AsyncSession:
    if _session_factory is None:
        raise RuntimeError("The workflow engine is not running")
    return _session_factory()


def get_agent_worker() -> AgentWorker:
    if _agent_worker is None:
        raise RuntimeError("This process cannot run agents")
    return _agent_worker


@asynccontextmanager
async def run_workflow_engine(
    database_url: str,
    session_factory: SessionFactory,
    schedules: Sequence[ScheduleInput],
    agent_worker: AgentWorker | None = None,
) -> AsyncIterator[None]:

    global _session_factory, _agent_worker
    _session_factory = session_factory
    _agent_worker = agent_worker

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
        _agent_worker = None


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
