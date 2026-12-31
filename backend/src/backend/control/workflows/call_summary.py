"""Asks for a summary of every phone call that ended, in the background."""

from uuid import UUID

from dbos import DBOS, SetWorkflowID
from sqlalchemy.ext.asyncio import AsyncSession

from backend.control.workflows.engine import get_call_summarizer
from backend.platform.events.models import OutboxEvent
from backend.platform.logs import correlation_id

# If it does not work, for example because OpenAI is down, try again after these waits.
SECONDS_TO_WAIT = (60, 600)


@DBOS.step()
async def try_summary(
    conversation_id: UUID, started_by: UUID, is_last_try: bool
) -> bool:
    """DBOS saves only True or False here, and never what the customer said."""
    work_id = f"{DBOS.workflow_id}:{DBOS.step_id}"
    previous = correlation_id.set(started_by)
    try:
        return await get_call_summarizer()(conversation_id, work_id, is_last_try)
    finally:
        correlation_id.reset(previous)


@DBOS.workflow(name="summarize_ended_call")
async def summarize_ended_call(conversation_id: UUID, started_by: UUID) -> None:
    for seconds in SECONDS_TO_WAIT:
        if await try_summary(conversation_id, started_by, False):
            return
        await DBOS.sleep_async(seconds)
    await try_summary(conversation_id, started_by, True)


async def start_summary(session: AsyncSession, event: OutboxEvent) -> None:
    """React to CallEnded.

    The ID comes from the event, and not from the call. A caller can come back from a
    transfer, and then the same call ends twice and needs a new summary.
    """
    with SetWorkflowID(f"summarize-call-{event.event_id}"):
        await DBOS.start_workflow_async(
            summarize_ended_call, event.subject_id, event.correlation_id
        )
