"""Writes down the text of pictures that were not clear enough for OCR."""

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.assistant.harness.definition import (
    AgentDefinition,
    AgentLimits,
    AgentOutput,
    Message,
    PdfFile,
    ToolContext,
)
from backend.business_setup.contract import AgentName, get_picture_pages


class PicturePages(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    pages: list[int] = Field(min_length=1)


class PageText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(description="The number of the page in the document")
    text: str = Field(description="Empty if there is no text on the page")


class PageTexts(AgentOutput):
    pages: list[PageText]


def write_message(content: bytes, numbers: list[int]) -> Message:
    return (
        f"The file contains these pages of a document, in this order: {numbers}",
        PdfFile(content),
    )


async def attach_pages(context: ToolContext, request: PicturePages) -> Message:
    async with context.session_factory() as session:
        content = await get_picture_pages(session, request.document_id, request.pages)
    return write_message(content, request.pages)


PICTURE_READER = AgentDefinition(
    name=AgentName.PICTURE_READER,
    version="1",
    instructions=(
        "Write down the text of each page, exactly as it is, line by line. Put each"
        " row of a table on one line. Copy every number with care. Do not correct,"
        " translate or explain anything, and write nothing that is not on the page."
        ' If you cannot read a word, write [?] there, and mention it in "unknown".'
    ),
    output_type=PageTexts,
    input_type=PicturePages,
    prepare=attach_pages,
    # Four pictures cost about 4 cents.
    limits=AgentLimits(
        max_steps=3,
        seconds_per_answer=120,
        max_seconds=300,
        max_dollars=Decimal("0.30"),
    ),
)
