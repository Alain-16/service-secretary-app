"""Answers text messages, and confirms booked visits, in the background."""

from datetime import datetime
from typing import Any
from uuid import UUID

from dbos import DBOS, SetWorkflowID
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Action, AgentName
from backend.control.gateway.requests import ActionRequest, AgentActor
from backend.control.gateway.submit import submit_action
from backend.control.workflows.engine import (
    find_text_desk,
    get_session_factory,
    get_text_desk,
)
from backend.platform.events.models import OutboxEvent
from backend.platform.logs import correlation_id

# If Twilio does not answer, try again after these waits.
SECONDS_TO_WAIT = (10, 60)

# --- A customer wrote ---------------------------------------------------------


@DBOS.step()
async def write_answer(message_id: int, started_by: UUID) -> int | None:
    """DBOS saves only the ID of the reply, and never what was written."""
    correlation_id.set(started_by)
    return await get_text_desk().answer(message_id)


@DBOS.step()
async def try_to_send(reply_id: int, is_last_try: bool) -> bool:
    return await get_text_desk().send(reply_id, is_last_try)


@DBOS.workflow(name="answer_text")
async def answer_text(message_id: int, started_by: UUID) -> None:
    reply_id = await write_answer(message_id, started_by)
    if reply_id is None:
        return  # they wrote again, and the answer to that is also for this one
    for seconds in SECONDS_TO_WAIT:
        if await try_to_send(reply_id, False):
            return
        await DBOS.sleep_async(seconds)
    await try_to_send(reply_id, True)


async def start_answer(session: AsyncSession, event: OutboxEvent) -> None:
    """React to TextReceived. The version of this event is the ID of the message."""
    with SetWorkflowID(f"answer-text-{event.source_version}"):
        await DBOS.start_workflow_async(
            answer_text, event.source_version, event.correlation_id
        )


# --- A visit was booked, moved or cancelled -------------------------------------------------------


@DBOS.step()
async def confirm_visit(
    visit_id: UUID, arrives_before: str | None, started_by: UUID
) -> None:
    correlation_id.set(started_by)
    if not await get_text_desk().needs_confirmation(visit_id):
        return
    # The gateway checks the permission, and an unclear result goes to a person. With
    # this key, it is never sent twice.
    request = ActionRequest(
        key=f"confirm-{visit_id}",
        action=Action.SEND_CONFIRMATION,
        target_id=visit_id,
        input={"arrives_before": arrives_before},
    )
    await submit_action(
        get_session_factory(), AgentActor(AgentName.RECEPTIONIST), request
    )


@DBOS.workflow(name="send_visit_confirmation")
async def send_visit_confirmation(
    visit_id: UUID, arrives_before: str | None, started_by: UUID
) -> None:
    await confirm_visit(visit_id, arrives_before, started_by)


async def start_confirmation(session: AsyncSession, event: OutboxEvent) -> None:
    """React to AppointmentConfirmed and AppointmentCancelled.

    The subject is the ID of the action that booked, moved or cancelled the visit.
    """
    if find_text_desk() is None:
        return  # this company does not use text messages
    with SetWorkflowID(f"confirm-visit-{event.subject_id}"):
        await DBOS.start_workflow_async(
            send_visit_confirmation,
            event.subject_id,
            event.payload.get("arrives_before"),
            event.correlation_id,
        )


# --- A customer stopped writing -----------------------------------------------


@DBOS.step()
async def review_one_chat() -> bool:
    desk = find_text_desk()
    return desk is not None and await desk.review_quiet_chat()


@DBOS.workflow(name="review_quiet_chats")
async def review_quiet_chats(planned_at: datetime, context: Any) -> None:
    while await review_one_chat():
        pass
