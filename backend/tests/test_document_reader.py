"""From an uploaded PDF to live rules, with pretend models."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from conftest import Login
from httpx2 import AsyncClient
from pdf_files import make_pdf
from pydantic_ai import BinaryContent, ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from test_documents import upload

from backend.assistant.evals.examples import Example
from backend.assistant.evals.replay import Replay, find_problems
from backend.assistant.harness.definition import PdfFile
from backend.assistant.harness.subagents import work_for_workflow
from backend.assistant.subagents.document_reader import write_pages
from backend.business_setup import document_rules
from backend.business_setup.contract import Page
from backend.business_setup.pdf_text import read_pages, take_pages
from backend.control.workflows import document_reading
from backend.control.workflows.engine import run_workflow_engine
from backend.entrypoints.worker import AGENTS, CONSUMERS, create_agent_worker
from backend.platform.events.delivery import deliver_next, prepare_deliveries
from backend.platform.identity.models import Role
from backend.platform.settings import Settings

pytestmark = pytest.mark.anyio

MANUAL = make_pdf("Deep cleaning 280 dollars per visit", "")
FOUND = {
    "unknown": ["The phone number"],
    "rulebook": {
        "services": [
            {
                "id": "deep",
                "name": "Deep cleaning",
                "offered": True,
                "price": {"type": "fixed", "amount": "280"},
            },
            {
                "id": "oven",
                "name": "Oven cleaning",
                "offered": True,
                "price": {"type": "fixed", "amount": "35"},
            },
        ]
    },
    "sources": [
        {
            "where": "services.deep",
            "page": 1,
            "quote": "Deep cleaning 280 dollars per visit",
        },
        {"where": "services.oven", "page": 2, "quote": "Oven cleaning 35 dollars"},
    ],
    "conflicts": [],
}


class PretendOpenAI:
    """A pretend model for both agents, with a backup."""

    def __init__(self) -> None:
        self.found: dict[str, Any] = FOUND
        self.picture = "Oven cleaning 35 dollars"
        self.is_blind = False
        self.failures = 0  # how often it is not available first
        self.received: list[ModelMessage] = []
        self.model = FallbackModel(
            FunctionModel(self.answer, model_name="gpt-6.2-sol"),
            FunctionModel(self.answer, model_name="gpt-6.1-terra"),
        )

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if self.failures:
            self.failures -= 1
            raise ModelAPIError("gpt", "Too busy")
        self.received.append(messages[-1])
        if "Write down the text" in info.instructions:
            pages = [{"page": 2, "text": self.picture}]
            result: dict[str, Any] = {"pages": pages, "unknown": []}
            if self.is_blind:
                result = {"nonsense": True}
        else:
            result = self.found
        return ModelResponse(parts=[ToolCallPart("final_result", result)])


@pytest.fixture
def openai() -> PretendOpenAI:
    return PretendOpenAI()


@pytest.fixture
async def ana(login: Login) -> AsyncClient:
    return await login("ana@example.com")


Finish = Callable[..., Awaitable[dict[str, Any]]]


@pytest.fixture
async def finish(
    openai: PretendOpenAI, test_database: str, session_factory
) -> AsyncIterator[Finish]:
    """Upload a file, and wait until the worker is done with it."""

    async def upload_and_wait(
        browser: AsyncClient, content: bytes = MANUAL
    ) -> dict[str, Any]:
        document = (await upload(browser, content, "manual.pdf")).json()
        await prepare_deliveries(session_factory, CONSUMERS)
        while await deliver_next(session_factory, CONSUMERS):
            pass
        async with asyncio.timeout(20):
            while document["status"] in ("waiting", "read"):
                await asyncio.sleep(0.1)
                address = f"/rulebook/documents/{document['id']}"
                document = (await browser.get(address)).json()
        return document

    worker = partial(work_for_workflow, AGENTS, openai.model, session_factory)
    async with run_workflow_engine(test_database, session_factory, [], worker):
        yield upload_and_wait


async def read_version(browser: AsyncClient, number: int, more: str = "") -> Any:
    return (await browser.get(f"/rulebook/versions/{number}{more}")).json()


@pytest.fixture(autouse=True)
def ocr(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """What OCR reads on the picture page. None means that it is not clear."""
    result: list[str | None] = [None]
    monkeypatch.setattr(document_rules, "read_picture", lambda *details: result[0])
    return result


# --- What goes live -----------------------------------------------------------


async def test_the_owners_document_goes_live_by_itself(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI
) -> None:
    document = await finish(ana)
    assert (document["status"], document["left_out"]) == ("finished", [])
    version = await read_version(ana, document["version_number"])
    assert version["status"] == "published"
    prices = [s["price"]["amount"] for s in version["rulebook"]["services"]]
    assert prices == ["280", "35"]
    assert {note["place"] for note in version["sources"]} == {
        "page 1",
        "page 2 (picture)",
    }

    # The owner is asked only about what the document does not say.
    review = await read_version(ana, document["version_number"], "/review")
    assert (review["conflicts"], review["without_source"]) == ([], [])
    assert "profile.name" in [gap["where"] for gap in review["gaps"]]

    # One model looked at the picture, and the reader got its text.
    runs = (await ana.get("/agents/runs")).json()
    assert [(run["agent"], run["models"]) for run in reversed(runs)] == [
        ("picture_reader", ["gpt-6.2-sol"]),
        ("document_reader", ["gpt-6.2-sol"]),
    ]
    assert len({run["correlation_id"] for run in runs}) == 1
    [picture] = [
        part
        for part in openai.received[0].parts[-1].content
        if isinstance(part, BinaryContent)
    ]
    assert read_pages(picture.data) == [""]  # only page 2
    assert "=== Page 2 ===\nOven cleaning 35" in str(
        openai.received[1].parts[-1].content
    )


async def test_a_clear_picture_never_goes_to_openai(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI, ocr: list[str | None]
) -> None:
    ocr[0] = "Oven cleaning  35 dollars"
    document = await finish(ana)
    version = await read_version(ana, document["version_number"])
    assert [s["id"] for s in version["rulebook"]["services"]] == ["deep", "oven"]
    [run] = (await ana.get("/agents/runs")).json()
    assert run["agent"] == "document_reader"
    assert "PDF" not in str(openai.received)


async def test_when_ocr_crashes_the_models_look(
    ana: AsyncClient, finish: Finish, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*details: Any) -> str:
        raise ValueError("A strange picture")

    monkeypatch.setattr(document_rules, "read_picture", crash)
    document = await finish(ana)
    assert (document["status"], document["left_out"]) == ("finished", [])


async def test_a_picture_that_nobody_can_read(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI
) -> None:
    openai.is_blind = True
    document = await finish(ana)
    version = await read_version(ana, document["version_number"])
    assert version["status"] == "published"  # the other rules do not wait
    assert [s["id"] for s in version["rulebook"]["services"]] == ["deep"]
    assert document["left_out"] == [
        "services: Oven cleaning",
        "page 2: we could not read this picture",
    ]


async def test_an_administrators_document_waits_for_the_owner(
    ana: AsyncClient, login: Login, finish: Finish
) -> None:
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    document = await finish(bob)
    version = await read_version(ana, document["version_number"])
    assert (document["status"], version["status"]) == ("finished", "draft")


async def test_a_second_document_adds_to_the_live_rules(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI
) -> None:
    await finish(ana)
    line = "Sofa cleaning 85 dollars"
    sofa = {
        "id": "sofa",
        "name": "Sofa cleaning",
        "offered": True,
        "price": {"type": "fixed", "amount": "85"},
    }
    openai.found = FOUND | {
        "rulebook": {"services": [sofa]},
        "sources": [{"where": "services.sofa", "page": 1, "quote": line}],
    }
    second = await finish(ana, make_pdf(line))
    version = await read_version(ana, second["version_number"])
    assert version["status"] == "published"
    assert [s["id"] for s in version["rulebook"]["services"]] == [
        "deep",
        "oven",
        "sofa",
    ]
    places = {n["where"]: n["place"] for n in version["sources"]}
    assert places["services.oven.price"] == "page 2 (picture)"  # still there


# --- When something goes wrong ------------------------------------------------


async def test_a_document_without_rules(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI
) -> None:
    openai.found = FOUND | {"rulebook": {}, "sources": []}
    document = await finish(ana)
    assert "no business rules" in document["problem"]
    assert (await ana.get("/rulebook/versions")).json() == []


async def test_when_the_agent_fails(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI
) -> None:
    openai.found = {"nonsense": True}
    document = await finish(ana)
    assert (document["status"], document["version_number"]) == ("failed", None)
    assert "not find the rules" in document["problem"]
    [case] = (await ana.get("/exceptions")).json()
    assert (case["agent"], case["failure"]) == ("document_reader", "bad_answer")


async def test_it_waits_when_openai_is_not_available(
    ana: AsyncClient, finish: Finish, openai: PretendOpenAI, monkeypatch
) -> None:
    monkeypatch.setattr(document_reading, "SECONDS_TO_WAIT", (0.1, 0.1))
    openai.failures = 2
    document = await finish(ana)
    version = await read_version(ana, document["version_number"])
    assert len(version["rulebook"]["services"]) == 2


async def test_without_a_key_the_owner_still_gets_an_answer(
    ana: AsyncClient, test_database: str, session_factory
) -> None:
    assert create_agent_worker(Settings(openai_api_key=None), session_factory) is None
    async with run_workflow_engine(test_database, session_factory, []):
        document = (await upload(ana, MANUAL)).json()
        await prepare_deliveries(session_factory, CONSUMERS)
        assert await deliver_next(session_factory, CONSUMERS)
        async with asyncio.timeout(20):
            while document["status"] != "failed":
                await asyncio.sleep(0.1)
                address = f"/rulebook/documents/{document['id']}"
                document = (await ana.get(address)).json()
    assert "contact support" in document["problem"]


# --- The new parts of the harness ---------------------------------------------


def test_taking_pages_out_of_a_pdf() -> None:
    content = make_pdf("One", "Two", "Three")
    assert read_pages(take_pages(content, [3, 1])) == ["Three", "One"]


def test_a_file_is_not_printed_in_logs_or_fingerprints() -> None:
    secret = PdfFile(b"Maria Lopez")
    assert "Maria" not in repr(secret)
    assert repr(secret) != repr(PdfFile(b"Another file"))


def test_a_page_that_nobody_could_read() -> None:
    pages = [Page("One"), Page(None, True)]
    text = write_pages(pages)
    assert "=== Page 2 ===\n(We could not read this page.)" in text
    assert "could not read" not in write_pages([Page("")])  # just an empty page


def test_words_that_an_answer_must_say() -> None:
    example = Example(str(uuid4()), "Hi", must_say=("85 dollars", "oven"))
    replay = Replay({"text": "The OVEN", "unknown": []}, [])
    assert find_problems(example, replay) == ['it did not say "85 dollars"']
