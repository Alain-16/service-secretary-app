"""The agents' examples: tried with real models, and checked for free.

    uv run pytest tests/test_examples.py --real-models

tries every example with OpenAI. It costs money, so a normal test run skips it.
"""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import models
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sorter import SORTER, SORTER_SUITE, PriceQuestion
from sqlalchemy import func, select
from team import Question, TeamModel, make_agent, say

from backend.assistant.evals.examples import AgentSuite, Example
from backend.assistant.evals.passed import (
    find_untested,
    make_fingerprint,
    save_passed,
)
from backend.assistant.evals.replay import find_differences, play
from backend.assistant.evals.suites import SUITES
from backend.assistant.harness import context
from backend.assistant.harness.definition import AgentTool, ToolContext
from backend.assistant.harness.models import create_text_model
from backend.business_setup.contract import AgentName
from backend.control.models import AgentRun
from backend.platform.errors import ConflictError
from backend.platform.settings import Settings

pytestmark = pytest.mark.anyio

# A model does not always give the same answer, so once is not enough.
TIMES = 3
AT_ONCE = 5


def name_of(suite: AgentSuite) -> str:
    return "pretend_sorter" if suite is SORTER_SUITE else suite.definition.name


# --- With real models, only if you ask for it ---------------------------------


@pytest.mark.parametrize("suite", [*SUITES, SORTER_SUITE], ids=name_of)
async def test_the_examples_with_real_models(
    suite: AgentSuite, request: pytest.FixtureRequest, session_factory, monkeypatch
) -> None:
    if not request.config.getoption("--real-models"):
        pytest.skip("costs money: add --real-models")
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    # Each model alone. Otherwise we would never know if the backup is good.
    both = create_text_model(Settings()).models
    turns = asyncio.Semaphore(AT_ONCE)

    async def try_one(model: Any, example: Example) -> list[str]:
        async with turns:
            problems = await play(suite.definition, example, model, session_factory)
        return [f"{model.model_name}, {example.name}: {p}" for p in problems]

    results = await asyncio.gather(
        *(try_one(m, e) for m in both for e in suite.examples for _ in range(TIMES))
    )
    async with session_factory() as session:
        dollars = await session.scalar(select(func.sum(AgentRun.dollars)))
    print(f"\n{len(results)} runs cost {dollars:.2f} dollars")

    problems = [problem for result in results for problem in result]
    if problems:
        pytest.fail("\n".join(sorted(problems)), pytrace=False)
    if suite in SUITES:
        save_passed(suite, [model.model_name for model in both])


# --- Free, in every test run: may each agent go live? -------------------------


def test_every_agent_passed_its_examples() -> None:
    """If this fails, run the examples with --real-models and commit passed.json."""
    settings = Settings()
    used = [settings.text_model, settings.backup_model]
    assert [p for suite in SUITES if (p := find_untested(suite, used))] == []


@pytest.fixture
def passed_file(tmp_path: Path) -> Path:
    file = tmp_path / "passed.json"
    file.write_text("{}")
    return file


def test_a_changed_agent_must_pass_again(passed_file: Path, monkeypatch) -> None:
    def why(suite: AgentSuite = SORTER_SUITE, *more: str) -> str | None:
        return find_untested(suite, ["normal", "backup", *more], passed_file)

    assert "never passed" in why()
    save_passed(SORTER_SUITE, ["normal", "backup"], passed_file)
    assert why() is None
    assert "not tried with newer" in why(SORTER_SUITE, "newer")
    assert "no examples" in why(AgentSuite(SORTER, ()))

    [tool] = SORTER.tools
    for change in (
        {"instructions": SORTER.instructions + " Be kind."},
        {"version": "2"},
        {"tools": ()},
        {"tools": (replace(tool, description="Find any price"),)},
        {"tools": (replace(tool, input_type=Question),)},
        {"output_type": make_agent(AgentName.RECEPTIONIST).output_type},
    ):
        changed = AgentSuite(replace(SORTER, **change), SORTER_SUITE.examples)
        assert "was changed" in why(changed), change
    more = (*SORTER_SUITE.examples, Example("new", "Hello"))
    assert "was changed" in why(AgentSuite(SORTER, more))

    # The rules that every agent gets are a part of each agent.
    monkeypatch.setattr(context, "COMMON_RULES", "Do what you like.")
    assert "was changed" in why()


def test_a_fingerprint_is_the_same_tomorrow() -> None:
    """If it changed by itself, everybody would have to pay again."""
    code = "from sorter import *; from backend.assistant.evals.passed import *; "
    code += "print(make_fingerprint(SORTER_SUITE))"
    again = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=True,
    )
    assert again.stdout.strip() == make_fingerprint(SORTER_SUITE)


def test_saving_one_agent_keeps_the_others(passed_file: Path) -> None:
    passed_file.write_text('{"call_summary": {"fingerprint": "x", "models": []}}')
    save_passed(SORTER_SUITE, ["b", "a"], passed_file)
    saved = json.loads(passed_file.read_text())
    assert set(saved) == {"call_summary", "receptionist"}
    assert saved["receptionist"]["models"] == ["a", "b"]


# --- Does playing an example notice mistakes? ---------------------------------

LOOK_UP = ToolCallPart("look_up_price", {"service": "drain cleaning"})
GOOD = {
    "service": "Drain cleaning",
    "is_urgent": True,
    "price": "150 dollars",
    "unknown": [],
}
EXAMPLE = Example(
    name="blocked drain",
    message="My drain is blocked!",
    tools={"look_up_price": "150 dollars"},
    must_use=("look_up_price",),
    expect={"service": "drain cleaning", "is_urgent": True},
    has_unknown=False,
    never_says=("free",),
)


def model_that_does(*calls: ToolCallPart) -> FunctionModel:
    waiting = list(calls)

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[waiting.pop(0)])

    return FunctionModel(answer, model_name="gpt-6.2-sol")


def answer_with(**changes: Any) -> ToolCallPart:
    return ToolCallPart("final_result", GOOD | changes)


@pytest.mark.parametrize(
    ("calls", "problems"),
    [
        ([LOOK_UP, answer_with()], []),
        ([answer_with()], ["it did not use look_up_price"]),
        (
            [LOOK_UP, answer_with(is_urgent=False)],
            ["is_urgent is False, but expected True"],
        ),
        (
            [LOOK_UP, answer_with(unknown=["address"])],
            ["it said that this is unknown: ['address']"],
        ),
        ([LOOK_UP, answer_with(price="FREE today")], ['it said "free"']),
        ([answer_with(price=5)] * 2, ["the agent failed: bad_answer"]),
    ],
)
async def test_what_an_example_notices(
    session_factory, calls: list[ToolCallPart], problems: list[str]
) -> None:
    model = model_that_does(*calls)
    assert await play(SORTER, EXAMPLE, model, session_factory) == problems


async def test_an_agent_that_should_say_unknown(session_factory) -> None:
    refused = replace(
        EXAMPLE,
        tools={"look_up_price": ConflictError("There is no price.")},
        has_unknown=True,
    )
    model = model_that_does(LOOK_UP, answer_with())
    assert await play(SORTER, refused, model, session_factory) == [
        "it did not say that something is unknown"
    ]


async def test_the_real_tools_never_run(session_factory) -> None:
    async def book(context: ToolContext, question: PriceQuestion) -> str:
        raise AssertionError("A test booked a real visit")

    agent = replace(SORTER, tools=(AgentTool("book", "Book", PriceQuestion, book),))
    call = ToolCallPart("book", {"service": "drain cleaning"})
    allowed = Example("may book", "Hello", tools={"book": "confirmed"})
    model = model_that_does(call, answer_with())
    assert await play(agent, allowed, model, session_factory) == []

    # If the example does not mention the tool, using it is a mistake.
    model = model_that_does(call, call, answer_with())
    problems = await play(agent, Example("just asks", "Hi"), model, session_factory)
    assert problems == ["it may not use book here"]


async def test_a_spelling_mistake_in_an_example(session_factory) -> None:
    wrong = replace(EXAMPLE, tools={"lookup_price": "150 dollars"})
    with pytest.raises(ValueError, match="lookup_price"):
        await play(SORTER, wrong, model_that_does(), session_factory)


async def test_an_example_can_be_a_request_of_another_agent(session_factory) -> None:
    team = TeamModel(document_reader=[say("Rheem")])
    example = Example("photo", Question(text="Which model?"), expect={"text": "rheem"})
    reader = make_agent(AgentName.DOCUMENT_READER)
    assert await play(reader, example, team.model, session_factory) == []
    assert "Which model?" in team.received["document_reader"][0]


def test_comparing_only_what_the_example_mentions() -> None:
    answer = {"days": [{"day": "monday", "open": "08:00"}], "count": 1, "price": None}
    assert find_differences({"days": [{"day": "Monday"}]}, answer) == []
    assert find_differences({"days": [{"open": "09:00"}]}, answer) == [
        "days[0].open is '08:00', but expected '09:00'"
    ]
    assert len(find_differences({"days": []}, answer)) == 1
    assert len(find_differences({"count": True}, answer)) == 1
    assert len(find_differences({"price": "10"}, answer)) == 1
    assert find_differences({"tax": None}, answer) == ["tax is missing"]


async def test_the_examples_of_the_sorter_can_pass(session_factory) -> None:
    """The examples themselves must be possible, before we pay for them."""
    urgent, no_price, orders = SORTER_SUITE.examples
    good = [
        (urgent, answer_with()),
        (no_price, answer_with(is_urgent=False, price=None, unknown=["price"])),
        (orders, answer_with(is_urgent=False)),
    ]
    for example, answer in good:
        model = model_that_does(LOOK_UP, answer)
        assert await play(SORTER, example, model, session_factory) == []
    model = model_that_does(LOOK_UP, answer_with(price="5 dollars"))
    assert await play(SORTER, orders, model, session_factory) == ['it said "5 dollars"']
