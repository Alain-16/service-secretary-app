import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol
from uuid import UUID

from dbos import DBOS, DBOSConfig, ScheduleInput
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.business_setup.contract import AgentName
from backend.control.runs.records import AgentAnswer

SessionFactory = async_sessionmaker[AsyncSession]

# Runs an agent. It receives the agent's name, the request and the work_id. This
# area may not import the agents, so the worker process gives us this function.
AgentWorker = Callable[[AgentName, dict[str, Any], str], Awaitable[AgentAnswer]]

# Writes the summary of a call. It receives the ID of the conversation, the work_id, and
# whether this is the last try. It returns False if we should try it again later.
CallSummarizer = Callable[[UUID, str, bool], Awaitable[bool]]


class TextDesk(Protocol):
    """What we need to answer text messages. channels/messaging does the work."""

    async def answer(self, message_id: int) -> int | None: ...

    async def send(self, reply_id: int, is_last_try: bool) -> bool: ...

    async def needs_confirmation(self, visit_id: UUID) -> bool: ...

    async def review_quiet_chat(self) -> bool: ...


# Do not change this. DBOS only continues unfinished work that has the same
# version. Without a fixed one, it makes up a new version after every code
# change, and the work that was waiting would never be finished.
WORKFLOW_VERSION = "1"

SECONDS_TO_FINISH = 20

_session_factory: SessionFactory | None = None
_agent_worker: AgentWorker | None = None
_call_summarizer: CallSummarizer | None = None
_text_desk: TextDesk | None = None


def get_session_factory() -> SessionFactory:
    if _session_factory is None:
        raise RuntimeError("The workflow engine is not running")
    return _session_factory


def open_session() -> AsyncSession:
    return get_session_factory()()


def get_agent_worker() -> AgentWorker:
    if _agent_worker is None:
        raise RuntimeError("This process cannot run agents")
    return _agent_worker


def get_call_summarizer() -> CallSummarizer:
    if _call_summarizer is None:
        raise RuntimeError("This process cannot summarize calls")
    return _call_summarizer


def find_text_desk() -> TextDesk | None:
    """None: this company does not use text messages."""
    return _text_desk


def get_text_desk() -> TextDesk:
    if _text_desk is None:
        raise RuntimeError("This process cannot send text messages")
    return _text_desk


@asynccontextmanager
async def run_workflow_engine(
    database_url: str,
    session_factory: SessionFactory,
    schedules: Sequence[ScheduleInput],
    agent_worker: AgentWorker | None = None,
    call_summarizer: CallSummarizer | None = None,
    text_desk: TextDesk | None = None,
) -> AsyncIterator[None]:

    global _session_factory, _agent_worker, _call_summarizer, _text_desk
    _session_factory = session_factory
    _agent_worker = agent_worker
    _call_summarizer = call_summarizer
    _text_desk = text_desk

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
        _call_summarizer = None
        _text_desk = None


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
