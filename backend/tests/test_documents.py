"""Uploading a document, and reading it in the background."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import Login
from httpx2 import AsyncClient
from pdf_files import make_pdf, protect
from sqlalchemy import func, inspect, select, update

from backend.business_setup import documents, pdf_text
from backend.business_setup.documents import list_documents
from backend.business_setup.models import Document
from backend.business_setup.pdf_text import (
    UnreadableDocumentError,
    clean,
    read_pages,
)
from backend.control.workflows import document_reading
from backend.control.workflows.engine import run_workflow_engine
from backend.entrypoints.worker import CONSUMERS
from backend.platform.events.delivery import deliver_next, prepare_deliveries
from backend.platform.events.models import EventDelivery, OutboxEvent
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio

RULES = make_pdf("Drain cleaning costs 150 dollars.", "We are closed on Sunday.")


async def upload(browser: AsyncClient, content: bytes, name: str = "rules.pdf") -> Any:
    files = {"file": (name, content, "application/pdf")}
    return await browser.post("/rulebook/documents", files=files)


@pytest.fixture
async def ana(login: Login) -> AsyncClient:
    return await login("ana@example.com")


# --- Reading a file -----------------------------------------------------------


def test_every_page_keeps_its_number() -> None:
    pages = read_pages(make_pdf("First", "", "Third"))
    assert pages == ["First", "", "Third"]


def test_a_scan_is_not_an_error() -> None:
    assert read_pages(make_pdf("", "")) == ["", ""]


def test_a_file_that_is_only_protected_against_changes() -> None:
    assert read_pages(protect(RULES, password=""))[1] == "We are closed on Sunday."


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (protect(RULES, password="secret"), "password"),
        (b"%PDF-1.4 and then nonsense", "damaged"),
        (RULES[: len(RULES) // 3], "damaged"),
    ],
    ids=["password", "nonsense", "half a file"],
)
def test_files_that_we_cannot_read(content: bytes, reason: str) -> None:
    with pytest.raises(UnreadableDocumentError, match=reason):
        read_pages(content)


def test_too_many_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_text, "MAX_PAGES", 2)
    assert len(read_pages(make_pdf("1", "2"))) == 2
    with pytest.raises(UnreadableDocumentError, match="more than 2 pages"):
        read_pages(make_pdf("1", "2", "3"))


def test_characters_that_the_database_refuses() -> None:
    assert clean(" a\x00b\ud800c é £ ") == "abc é £"


# --- Uploading ----------------------------------------------------------------


async def test_an_upload_is_saved_and_announced_together(
    ana: AsyncClient, session_factory
) -> None:
    answer = await upload(ana, RULES)
    assert answer.status_code == 201
    document = answer.json()
    assert (document["name"], document["status"]) == ("rules.pdf", "waiting")
    async with session_factory() as session:
        event = (await session.scalars(select(OutboxEvent))).one()
        content = await session.scalar(select(Document.content))
    assert (event.event_type, str(event.subject_id)) == (
        "DocumentUploaded",
        document["id"],
    )
    assert content == RULES


async def test_what_is_refused(ana: AsyncClient, session_factory) -> None:
    assert (
        await upload(ana, b"PK\x03\x04 a Word file", "rules.pdf")
    ).status_code == 409
    assert (await upload(ana, b"")).status_code == 409
    too_large = RULES + b" " * 20 * 1024 * 1024
    assert (await upload(ana, too_large)).status_code == 413
    assert (await ana.post("/rulebook/documents")).status_code == 422
    async with session_factory() as session:
        for table in (Document, OutboxEvent):
            assert await session.scalar(select(func.count()).select_from(table)) == 0


async def test_a_very_long_name(ana: AsyncClient) -> None:
    document = (await upload(ana, RULES, "a" * 300 + ".pdf")).json()
    assert len(document["name"]) == 200
    assert document["name"].endswith(".pdf")


async def test_who_may_use_documents(login: Login, visitor: AsyncClient) -> None:
    tom = await login("tom@example.com", Role.TECHNICIAN)
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    assert (await upload(visitor, RULES)).status_code == 401
    assert (await upload(tom, RULES)).status_code == 403
    document = (await upload(bob, RULES)).json()
    for address in ("", f"/{document['id']}"):
        assert (await tom.get(f"/rulebook/documents{address}")).status_code == 403
    assert (await bob.get(f"/rulebook/documents/{uuid4()}")).status_code == 404


async def test_a_list_does_not_load_the_files(
    ana: AsyncClient, session_factory
) -> None:
    await upload(ana, RULES, "old.pdf")
    await upload(ana, RULES, "new.pdf")
    async with session_factory() as session:
        found = await list_documents(session)
    assert [document.name for document in found] == ["new.pdf", "old.pdf"]
    assert {"content", "pages"} <= inspect(found[0]).unloaded
    assert len((await ana.get("/rulebook/documents")).json()) == 2


# --- The worker ---------------------------------------------------------------


@pytest.fixture
async def engine(
    test_database: str, session_factory, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    async def do_nothing(*details: Any) -> None:
        """These tests are only about the text. test_document_reader.py does more."""

    monkeypatch.setattr(document_reading, "find_rules", do_nothing)
    async with run_workflow_engine(test_database, session_factory, []):
        yield


Finish = Callable[[str], Awaitable[dict[str, Any]]]


@pytest.fixture
def finish(engine: None, ana: AsyncClient, session_factory) -> Finish:
    """Deliver the waiting events, and wait until the document is read."""

    async def deliver_and_wait(document_id: str) -> dict[str, Any]:
        await prepare_deliveries(session_factory, CONSUMERS)
        while await deliver_next(session_factory, CONSUMERS):
            pass
        async with asyncio.timeout(20):
            while True:
                answer = await ana.get(f"/rulebook/documents/{document_id}")
                if answer.json()["status"] != "waiting":
                    return answer.json()
                await asyncio.sleep(0.1)

    return deliver_and_wait


async def test_the_worker_reads_the_document(ana: AsyncClient, finish: Finish) -> None:
    content = make_pdf("Drain cleaning costs 150 dollars.", "")
    document = await finish((await upload(ana, content)).json()["id"])
    assert (document["status"], document["problem"]) == ("read", None)
    assert document["pages"] == ["Drain cleaning costs 150 dollars.", ""]
    assert document["pages_without_text"] == [2]


async def test_the_owner_hears_why_it_failed(ana: AsyncClient, finish: Finish) -> None:
    locked = protect(RULES, password="secret")
    document = await finish((await upload(ana, locked)).json()["id"])
    assert (document["status"], document["pages"]) == ("failed", None)
    assert "has a password" in document["problem"]


async def test_a_mistake_in_our_code_also_gets_an_answer(
    ana: AsyncClient, finish: Finish, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(content: bytes) -> list[str]:
        raise KeyError("/Font")

    monkeypatch.setattr(documents, "read_pages", crash)
    document = await finish((await upload(ana, RULES)).json()["id"])
    assert document["status"] == "failed"
    assert "Contact support" in document["problem"]


async def test_an_event_that_arrives_twice(
    ana: AsyncClient, finish: Finish, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    times_read = []

    def count(content: bytes) -> list[str]:
        times_read.append(content)
        return ["Text"]

    monkeypatch.setattr(documents, "read_pages", count)
    document_id = (await upload(ana, RULES)).json()["id"]
    await finish(document_id)
    async with session_factory() as session:
        await session.execute(update(EventDelivery).values(status="waiting"))
        # If it were read again, this would become "read" again.
        await session.execute(
            update(Document)
            .where(Document.id == UUID(document_id))
            .values(status="waiting", pages=None)
        )
        await session.commit()
    await prepare_deliveries(session_factory, CONSUMERS)
    assert await deliver_next(session_factory, CONSUMERS)
    await asyncio.sleep(1)
    assert len(times_read) == 1
