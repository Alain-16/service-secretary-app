from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from pydantic import BaseModel, ConfigDict

from backend.business_setup.documents import (
    find_document,
    list_documents,
    save_document,
)
from backend.business_setup.models import Document, DocumentStatus
from backend.business_setup.router import Editor, get_editor
from backend.platform.database import DatabaseSession

MAX_MEGABYTES = 20

router = APIRouter(
    prefix="/rulebook/documents",
    tags=["documents"],
    dependencies=[Depends(get_editor)],
)


class DocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    status: DocumentStatus
    problem: str | None  # why we could not read it, in words for the owner
    # The rulebook version with the rules. See /rulebook/versions/{number}/review.
    version_number: int | None
    # What an agent found, but our code could not find in the document.
    left_out: list[str]
    uploaded_by: UUID
    uploaded_at: datetime


class DocumentDetails(DocumentSummary):
    pages: list[str] | None

    pages_without_text: list[int]


@router.post(
    "",
    response_model=DocumentSummary,
    status_code=status.HTTP_201_CREATED,
    max_body_size=MAX_MEGABYTES * 1024 * 1024,
)
async def upload_document(
    file: UploadFile, editor: Editor, session: DatabaseSession
) -> Document:
    return await save_document(session, editor, file.filename or "", await file.read())


@router.get("", response_model=list[DocumentSummary])
async def show_documents(session: DatabaseSession) -> list[Document]:
    return await list_documents(session)


@router.get("/{document_id}", response_model=DocumentDetails)
async def show_document(document_id: UUID, session: DatabaseSession) -> Document:
    document = await find_document(session, document_id)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown document")
    return document
