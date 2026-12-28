"""Turns an uploaded document into business rules, in the background."""

import logging
from typing import Any
from uuid import UUID

from dbos import DBOS, SetWorkflowID
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import (
    AgentName,
    give_up,
    read_document,
    read_with_ocr,
    save_document_rules,
    save_pictures,
)
from backend.control.models import FailureKind
from backend.control.runs.records import AgentAnswer
from backend.control.workflows.agent_step import ask_agent
from backend.control.workflows.engine import open_session
from backend.platform.events.models import OutboxEvent

logger = logging.getLogger(__name__)

# One step. With more pages at once, a model is less careful, and after a crash we
# would have to do more work again.
PICTURES_AT_ONCE = 4

# If OpenAI does not answer, try again after these waits. Nobody is on the phone.
SECONDS_TO_WAIT = (60, 600)


@DBOS.step(retries_allowed=True)
async def read_text(document_id: UUID) -> list[int] | None:
    async with open_session() as session:
        return await read_document(session, document_id)


@DBOS.step(retries_allowed=True)
async def try_ocr(document_id: UUID, numbers: list[int]) -> list[int]:
    """Return the pages that OCR could not read."""
    async with open_session() as session:
        return await read_with_ocr(session, document_id, numbers)


@DBOS.step(retries_allowed=True)
async def keep_pictures(document_id: UUID, output: dict[str, Any]) -> None:
    texts = {page["page"]: page["text"] for page in output["pages"]}
    async with open_session() as session:
        await save_pictures(session, document_id, texts)


@DBOS.step(retries_allowed=True)
async def keep_rules(document_id: UUID, output: dict[str, Any]) -> None:
    # "unknown" is for people. Our own code finds what is missing.
    rules = {name: value for name, value in output.items() if name != "unknown"}
    async with open_session() as session:
        await save_document_rules(session, document_id, rules)


@DBOS.step(retries_allowed=True)
async def stop_with_a_reason(document_id: UUID) -> None:
    async with open_session() as session:
        await give_up(session, document_id)


@DBOS.workflow(name="read_uploaded_document")
async def read_uploaded_document(document_id: UUID, started_by: UUID) -> None:
    pictures = await read_text(document_id)
    if pictures is None:
        return  # the owner already sees why
    try:
        await find_rules(document_id, pictures, started_by)
    except Exception:
        # The document must never wait forever without an answer.
        logger.exception("No rules from document %s", document_id)
        await stop_with_a_reason(document_id)


async def ask_patiently(
    agent: AgentName, request: dict[str, Any], started_by: UUID
) -> AgentAnswer:
    """Ask an agent, and try again later if OpenAI has a problem.

    DBOS remembers when the wait ends, so it also continues after a restart.
    """
    for seconds in SECONDS_TO_WAIT:
        answer = await ask_agent(agent, request, started_by)
        if answer.failure is not FailureKind.MODEL_UNAVAILABLE:
            return answer
        await DBOS.sleep_async(seconds)
    return await ask_agent(agent, request, started_by)


async def find_rules(document_id: UUID, pictures: list[int], started_by: UUID) -> None:
    # First OCR: it is free, and the pages stay on this server.
    unclear = []
    for numbers in in_groups(pictures):
        unclear += await try_ocr(document_id, numbers)

    # Only the pages that OCR could not read go to an AI model.
    for numbers in in_groups(unclear):
        request = {"document_id": str(document_id), "pages": numbers}
        seen = await ask_patiently(AgentName.PICTURE_READER, request, started_by)
        if seen.output is not None:
            await keep_pictures(document_id, seen.output)

    request = {"document_id": str(document_id)}
    answer = await ask_patiently(AgentName.DOCUMENT_READER, request, started_by)
    if answer.output is None:
        await stop_with_a_reason(document_id)
    else:
        await keep_rules(document_id, answer.output)


def in_groups(numbers: list[int]) -> list[list[int]]:
    return [
        numbers[start : start + PICTURES_AT_ONCE]
        for start in range(0, len(numbers), PICTURES_AT_ONCE)
    ]


async def start_reading(session: AsyncSession, event: OutboxEvent) -> None:
    """React to DocumentUploaded. It only starts the work, so it is quick.

    An event can arrive twice. But DBOS starts only one workflow for each ID, so
    the second time nothing happens.
    """
    with SetWorkflowID(f"read-document-{event.subject_id}"):
        await DBOS.start_workflow_async(
            read_uploaded_document, event.subject_id, event.correlation_id
        )
