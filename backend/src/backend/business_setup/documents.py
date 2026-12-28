import asyncio
import logging
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.business_setup.events import DocumentUploaded
from backend.business_setup.models import Document, DocumentStatus
from backend.business_setup.pdf_text import UnreadableDocumentError, read_pages
from backend.business_setup.versions import check_may_edit
from backend.platform.errors import ConflictError
from backend.platform.events.publishing import publish_event
from backend.platform.identity.models import User

logger = logging.getLogger(__name__)

LONGEST_NAME = 200


async def save_document(
    session: AsyncSession, user: User, name: str, content: bytes
) -> Document:
    """Save the file, and tell the worker that there is something to read."""
    check_may_edit(user)
    # The name can lie, so look at the file itself. The standard allows some
    # other bytes before this mark.
    if b"%PDF-" not in content[:1024]:
        raise ConflictError("This is not a PDF file.")

    document = Document(
        id=uuid4(),
        name=name.strip()[-LONGEST_NAME:] or "document.pdf",
        content=content,
        uploaded_by=user.id,
    )
    session.add(document)
    publish_event(
        session,
        DocumentUploaded(),
        source="business_setup",
        subject_id=document.id,
        source_version=1,
    )
    # One commit for both. So there is never a document that nobody reads.
    await session.commit()
    # PostgreSQL filled in the time. Load it, but not the whole file.
    await session.refresh(document, ["uploaded_at"])
    logger.info("User %s uploaded document %s", user.id, document.id)
    return document


async def list_documents(session: AsyncSession) -> list[Document]:
    """Return all documents, the newest first, without their content."""
    return list(
        await session.scalars(select(Document).order_by(Document.uploaded_at.desc()))
    )


async def find_document(session: AsyncSession, document_id: UUID) -> Document | None:
    """Return one document with its text, but without the file itself."""
    return await session.get(
        Document,
        document_id,
        options=[undefer(Document.pages)],
        populate_existing=True,
    )


async def read_document(session: AsyncSession, document_id: UUID) -> list[int] | None:
    """Take the text out of the file and save it, or save why we cannot.

    Return the numbers of the pages without text, or None if we cannot read it.
    """
    document = await session.get_one(
        Document, document_id, options=[undefer(Document.content)]
    )
    try:
        # Reading a long PDF keeps the processor busy for seconds. In a separate
        # thread, the rest of the worker can continue.
        document.pages = await asyncio.to_thread(read_pages, document.content)
        document.status = DocumentStatus.READ
        document.problem = None
    except UnreadableDocumentError as error:
        save_problem(document, str(error))
    except Exception:
        # Every strange file must end with an answer. Otherwise the owner waits
        # forever for a document that nobody reads.
        logger.exception("Document %s could not be read", document_id)
        save_problem(document, "Something went wrong on our side. Contact support.")
    await session.commit()
    logger.info("Document %s: %s", document_id, document.status)
    is_read = document.status is DocumentStatus.READ
    return document.pages_without_text if is_read else None


def save_problem(document: Document, problem: str) -> None:
    document.status = DocumentStatus.FAILED
    document.problem = problem
