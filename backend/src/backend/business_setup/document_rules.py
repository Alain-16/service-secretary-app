"""Turns what the agents found in a document into a version of the rulebook."""

import asyncio
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.business_setup.adding import add_rules
from backend.business_setup.documents import find_document, save_problem
from backend.business_setup.models import Document, DocumentStatus
from backend.business_setup.ocr import read_picture
from backend.business_setup.pdf_text import clean, take_pages
from backend.business_setup.proof import FoundRules, Page, keep_proven
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.sources import Conflict, SourceNote, list_known_rules
from backend.business_setup.versions import (
    find_published_version,
    publish,
    read_notes,
    save_draft,
)
from backend.platform.identity.models import Role, User

logger = logging.getLogger(__name__)


# --- What the agents need -----------------------------------------------------


async def get_picture_pages(
    session: AsyncSession, document_id: UUID, numbers: list[int]
) -> bytes:
    """Return a small PDF with only these pages."""
    document = await session.get_one(
        Document, document_id, options=[undefer(Document.content)]
    )
    return take_pages(document.content, numbers)


async def get_pages(session: AsyncSession, document_id: UUID) -> list[Page]:
    """Return the text of every page, also of the pictures if we have that."""
    document = await session.get_one(
        Document,
        document_id,
        options=[undefer(Document.pages), undefer(Document.pictures)],
        populate_existing=True,
    )
    return [
        Page(text) if text else Page(document.pictures.get(str(number)), True)
        for number, text in enumerate(document.pages, start=1)
    ]


# --- Reading the pictures ------------------------------------------------------


async def read_with_ocr(
    session: AsyncSession, document_id: UUID, numbers: list[int]
) -> list[int]:
    """Read these pages on our own server. Return the ones that were not clear."""
    document = await session.get_one(
        Document, document_id, options=[undefer(Document.content)]
    )
    texts: dict[int, str] = {}
    for number in numbers:
        try:
            # Several seconds of work, so not in the way of the other tasks.
            text = await asyncio.to_thread(read_picture, document.content, number)
        except Exception:
            logger.exception("OCR failed on page %d of %s", number, document_id)
            text = None
        if text is not None:
            texts[number] = text
    await save_pictures(session, document_id, texts)
    return [number for number in numbers if number not in texts]


async def save_pictures(
    session: AsyncSession, document_id: UUID, texts: Mapping[int, str]
) -> None:
    """Save the text of these picture pages."""
    document = await session.get_one(
        Document,
        document_id,
        options=[undefer(Document.pictures)],
        with_for_update=True,
        populate_existing=True,
    )
    # A new dict, because SQLAlchemy does not notice a change inside the old one.
    document.pictures = document.pictures | {
        str(number): clean(text) for number, text in texts.items()
    }
    await session.commit()


# --- What the agents found ----------------------------------------------------


async def save_document_rules(
    session: AsyncSession, document_id: UUID, output: dict[str, Any]
) -> None:
    """Check what the agent found, save it, and let the proven rules go live."""
    document = await find_document(session, document_id)
    if document.version_number is not None:
        return  # this step ran before, just before a crash
    found = FoundRules.model_validate(output)
    pages = await get_pages(session, document_id)
    proven = keep_proven(found, pages, document.name)
    if not list_known_rules(proven.rulebook):
        save_problem(document, "We found no business rules in this document.")
        await session.commit()
        return

    uploader = await session.get_one(User, document.uploaded_by)
    published = await find_published_version(session)
    rulebook = Rulebook.model_validate(proven.rulebook)
    notes: list[SourceNote] = list(proven.notes)
    conflicts = proven.conflicts
    if published is not None:
        rulebook, notes, conflicts = add_rules(
            published.rulebook,
            read_notes(published),
            [Conflict.model_validate(conflict) for conflict in published.conflicts],
            proven,
        )
    draft = await save_draft(
        session,
        uploader,
        rulebook,
        notes,
        conflicts,
        based_on=published.number if published else None,
    )
    # The owner wrote these rules and uploaded them, so nobody has to approve them
    # again. From an administrator, they wait as a draft for the owner.
    if uploader.role is Role.OWNER and uploader.is_active:
        await publish(session, uploader, draft)

    document.version_number = draft.number
    document.left_out = proven.left_out + [
        f"page {number}: we could not read this picture"
        for number, page in enumerate(pages, start=1)
        if page.text is None
    ]
    document.status = DocumentStatus.FINISHED
    await session.commit()
    logger.info(
        "Document %s became version %s: %d rules proven, %d questions, %d left out",
        document_id,
        draft.number,
        len(proven.notes),
        len(proven.conflicts),
        len(proven.left_out),
    )


async def give_up(session: AsyncSession, document_id: UUID) -> None:
    """The agents could not finish. The exceptions list has the details."""
    document = await find_document(session, document_id)
    if document.status is DocumentStatus.READ:
        save_problem(
            document,
            "We could read this document, but not find the rules in it. Upload it"
            " again later. If that does not help, contact support.",
        )
        await session.commit()
