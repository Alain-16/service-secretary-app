"""The harness, tried with a pretend model that follows a script."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pydantic_ai
import pytest
from pydantic import SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sorter import SORTER, PriceQuestion, SortedMessage

from backend.assistant.harness.definition import AgentTool, ToolContext
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.models import create_text_model
from backend.assistant.harness.runners.text import run_agent
from backend.business_setup.contract import AgentName
from backend.platform.errors import NotAllowedError
from backend.platform.settings import Settings

pytestmark = pytest.mark.anyio

ANSWER = {
    "service": "drain cleaning",
    "is_urgent": True,
    "price": "150 dollars",
    "unknown": [],
}


@pytest.fixture
def context(session_factory) -> ToolContext:
    return ToolContext(AgentName.RECEPTIONIST, session_factory)


class ScriptedModel:
    """Does the listed calls one by one, and remembers what it received.

    Pydantic AI treats the final answer as a tool too, named "final_result".
    """

    def __init__(self, *calls: tuple[str, dict[str, Any]]) -> None:
        self.calls = list(calls)
        self.received: list[str] = []
        self.info: AgentInfo | None = None
        self.model = FunctionModel(self.answer, model_name="gpt-6.2-sol")

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.info = info
        self.received.append(str(messages[-1]))
        name, details = self.calls.pop(0)
        return ModelResponse(parts=[ToolCallPart(name, details)])


def final(**changes: Any) -> tuple[str, dict[str, Any]]:
    return "final_result", ANSWER | changes


Run = Callable[..., Awaitable[SortedMessage]]


@pytest.fixture
def run(context: ToolContext) -> Run:
    async def run_script(script: ScriptedModel, definition=SORTER) -> SortedMessage:
        message = "My drain is blocked!"
        return await run_agent(definition, script.model, context, message)

    return run_script


async def test_an_agent_uses_its_tool_and_answers(run: Run) -> None:
    script = ScriptedModel(("look_up_price", {"service": "Drain cleaning"}), final())
    answer = await run(script)
    assert answer == SortedMessage(**ANSWER)
    assert "My drain is blocked!" in script.received[0]
    assert "150 dollars" in script.received[1]


async def test_the_model_sees_the_rules_and_only_its_own_tools(run: Run) -> None:
    script = ScriptedModel(final())
    await run(script)
    assert script.info is not None
    assert "Never guess" in script.info.instructions
    assert SORTER.instructions in script.info.instructions
    [tool] = script.info.function_tools
    assert (tool.name, tool.description) == (
        "look_up_price",
        "Find the price of one of our services",
    )
    # The model is told which details to send, and nothing about our context.
    assert list(tool.parameters_json_schema["properties"]) == ["service"]


@pytest.mark.parametrize(
    ("mistake", "message"),
    [
        ({"is_urgent": "perhaps"}, "is_urgent"),
        ({"discount": "50%"}, "discount"),  # a field that we did not ask for
    ],
)
async def test_a_wrong_answer_gets_one_second_chance(
    run: Run, mistake: dict[str, Any], message: str
) -> None:
    script = ScriptedModel(final(**mistake), final())
    assert (await run(script)).is_urgent is True
    assert message in script.received[1]

    with pytest.raises(AgentFailedError):
        await run(ScriptedModel(final(**mistake), final(**mistake), final()))


async def test_an_answer_must_say_what_is_unknown(run: Run) -> None:
    forgot = {name: value for name, value in ANSWER.items() if name != "unknown"}
    script = ScriptedModel(("final_result", forgot), final(unknown=["address"]))
    assert (await run(script)).unknown == ["address"]
    assert "unknown" in script.received[1]


@pytest.mark.parametrize("details", [{}, {"service": ""}, {"service": "x", "vip": 1}])
async def test_a_wrong_tool_input_never_reaches_the_tool(
    run: Run,
    details: dict[str, Any],
) -> None:
    received = []

    async def remember(context: ToolContext, question: PriceQuestion) -> str:
        received.append(question)
        return "150 dollars"

    right = ("look_up_price", {"service": "drain cleaning"})
    script = ScriptedModel(("look_up_price", details), right, final())
    await run(script, with_tool(remember))
    assert received == [PriceQuestion(service="drain cleaning")]


def with_tool(function: Callable[..., Any]):
    tool = AgentTool("look_up_price", "Find a price", PriceQuestion, function)
    return replace(SORTER, tools=(tool,))


async def test_a_tool_receives_our_context(run: Run, context: ToolContext) -> None:
    received = []

    async def remember(given: ToolContext, question: PriceQuestion) -> str:
        received.append(given)
        return "150 dollars"

    call = ("look_up_price", {"service": "drain cleaning"})
    await run(ScriptedModel(call, final()), with_tool(remember))
    [given] = received
    assert replace(given, run=None) == context


async def test_a_refusal_is_an_answer_and_not_a_crash(run: Run) -> None:
    call = ("look_up_price", {"service": "roof repair"})
    script = ScriptedModel(call, final(price=None, unknown=["price"]))
    assert (await run(script)).price is None
    assert "There is no price for roof repair." in script.received[1]

    async def refuse(context: ToolContext, question: PriceQuestion) -> str:
        raise NotAllowedError("You may not see prices.")

    script = ScriptedModel(call, final(price=None))
    await run(script, with_tool(refuse))
    assert "You may not see prices." in script.received[1]


async def test_a_broken_tool_stops_the_agent(
    run: Run, caplog: pytest.LogCaptureFixture
) -> None:
    async def crash(context: ToolContext, question: PriceQuestion) -> str:
        raise RuntimeError("The price list is broken")

    call = ("look_up_price", {"service": "drain cleaning"})
    with pytest.raises(AgentFailedError) as failure:
        await run(ScriptedModel(call, final()), with_tool(crash))
    assert "price list" not in str(failure.value)  # details belong in the logs
    assert "The price list is broken" in caplog.text


async def test_a_tool_that_the_agent_does_not_have(run: Run) -> None:
    call = ("issue_refund", {"amount": 500})
    with pytest.raises(AgentFailedError):
        await run(ScriptedModel(call, call, final()))


def test_the_real_model_needs_a_key_and_stores_nothing() -> None:
    settings = Settings(openai_api_key=None)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        create_text_model(settings)

    settings = Settings(openai_api_key=SecretStr("pretend"), text_model="some-model")
    model = create_text_model(settings)
    assert isinstance(model, FallbackModel)
    assert [m.model_name for m in model.models] == ["some-model", settings.backup_model]
    assert [m.settings["openai_store"] for m in model.models] == [False, False]


def test_no_daily_update_check() -> None:
    assert pydantic_ai.BANNER_ENABLED is False


async def test_tests_cannot_use_a_real_model(context: ToolContext) -> None:
    model = create_text_model(Settings(openai_api_key=SecretStr("pretend")))
    with pytest.raises(AgentFailedError) as failure:
        await run_agent(SORTER, model, context, "Hello")
    assert "ALLOW_MODEL_REQUESTS" in str(failure.value.__cause__)
