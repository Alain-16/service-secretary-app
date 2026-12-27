"""An agent must stop in time, and say why it stopped."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from conftest import Login
from pydantic_ai import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sorter import SORTER, PriceQuestion, SortedMessage
from test_harness import ANSWER

from backend.assistant.harness.definition import AgentLimits, AgentTool, ToolContext
from backend.assistant.harness.failures import AgentFailedError, FailureKind
from backend.assistant.harness.runners.text import run_agent
from backend.business_setup.contract import AgentName
from backend.control.off_switch import restart_agent, stop_agent
from backend.platform.identity.models import User
from backend.platform.identity.users import find_user_by_email

pytestmark = pytest.mark.anyio

ASK_PRICE = ToolCallPart("look_up_price", {"service": "drain cleaning"})
FINISH = ToolCallPart("final_result", ANSWER)


def model_that(
    *calls: ToolCallPart, name: str = "gpt-6.2-sol", tokens: int = 100
) -> FunctionModel:
    """A model that does these calls, and repeats the last one forever."""
    waiting = list(calls)

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        call = waiting.pop(0) if len(waiting) > 1 else waiting[0]
        return ModelResponse(
            parts=[ToolCallPart(call.tool_name, call.args)],
            usage=RequestUsage(input_tokens=tokens),
        )

    return FunctionModel(answer, model_name=name)


def broken_model() -> FunctionModel:
    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelAPIError("gpt-6.2-sol", "Too busy")

    return FunctionModel(fail)


Run = Callable[..., Any]


@pytest.fixture
def run(session_factory) -> Run:
    async def run_sorter(
        model: Model, tool: Callable[..., Any] | None = None, **limits: Any
    ) -> SortedMessage:
        definition = replace(SORTER, limits=AgentLimits(**limits))
        if tool is not None:
            price = AgentTool("look_up_price", "Find a price", PriceQuestion, tool)
            definition = replace(definition, tools=(price,))
        context = ToolContext(definition.name, session_factory)
        return await run_agent(definition, model, context, "My drain is blocked!")

    return run_sorter


async def kind_of_failure(running: Any) -> FailureKind:
    with pytest.raises(AgentFailedError) as failure:
        await running
    return failure.value.kind


# --- Limits -------------------------------------------------------------------


async def test_an_agent_that_repeats_itself_is_stopped(run: Run) -> None:
    prices_asked = []

    async def count(context: ToolContext, question: PriceQuestion) -> str:
        prices_asked.append(question)
        return "150 dollars"

    failure = await kind_of_failure(run(model_that(ASK_PRICE), count, max_steps=3))
    assert failure == "limit_reached"
    assert len(prices_asked) == 3


async def test_an_expensive_agent_is_stopped(run: Run) -> None:
    # gpt-6.2-sol costs 2 dollars for a million tokens, so 0.02 for each step.
    def expensive() -> FunctionModel:
        return model_that(ASK_PRICE, ASK_PRICE, FINISH, tokens=10_000)

    assert await run(expensive(), max_dollars=Decimal("0.07"))
    failure = await kind_of_failure(run(expensive(), max_dollars=Decimal("0.05")))
    assert failure == "limit_reached"


async def test_a_model_without_a_known_price_is_stopped(run: Run) -> None:
    new_model = model_that(ASK_PRICE, FINISH, name="a-very-new-model")
    assert await kind_of_failure(run(new_model)) == "limit_reached"


async def test_a_slow_model_or_tool_is_stopped(run: Run) -> None:
    async def think(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await asyncio.sleep(30)
        raise AssertionError("This should have been stopped")

    async def search(context: ToolContext, question: PriceQuestion) -> str:
        await asyncio.sleep(30)
        return "150 dollars"

    slow_model = run(FunctionModel(think, model_name="gpt-6.2-sol"), max_seconds=0.3)
    slow_tool = run(model_that(ASK_PRICE, FINISH), search, max_seconds=0.3)
    async with asyncio.timeout(10):
        assert await kind_of_failure(slow_model) == "limit_reached"
        assert await kind_of_failure(slow_tool) == "limit_reached"


async def test_a_tool_that_gives_up_is_not_our_limit(run: Run) -> None:
    async def give_up(context: ToolContext, question: PriceQuestion) -> str:
        raise TimeoutError

    model = model_that(ASK_PRICE, FINISH)
    assert await kind_of_failure(run(model, give_up)) == "broken"


# --- When the model does not work ---------------------------------------------


async def test_the_backup_model_takes_over(run: Run) -> None:
    models = FallbackModel(broken_model(), model_that(ASK_PRICE, FINISH))
    assert (await run(models)).price == "150 dollars"


async def test_when_both_models_fail(run: Run) -> None:
    models = FallbackModel(broken_model(), broken_model())
    assert await kind_of_failure(run(models)) == "model_unavailable"


async def test_a_model_that_keeps_making_mistakes(run: Run) -> None:
    nonsense = model_that(ToolCallPart("final_result", {"price": 5}))
    assert await kind_of_failure(run(nonsense)) == "bad_answer"


# --- The off switch -----------------------------------------------------------


@pytest.fixture
async def ana(login: Login, session_factory) -> User:
    await login("ana@example.com")
    async with session_factory() as session:
        return await find_user_by_email(session, "ana@example.com")


@pytest.mark.parametrize("agent", [AgentName.RECEPTIONIST, None])
async def test_a_stopped_agent_does_not_start(
    ana: User, run: Run, session_factory, caplog, agent: AgentName | None
) -> None:
    asked = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        asked.append(messages)
        return ModelResponse(parts=[FINISH])

    model = FunctionModel(answer, model_name="gpt-6.2-sol")
    async with session_factory() as session:
        await stop_agent(session, ana, agent, "It gave wrong prices")
    assert await kind_of_failure(run(model)) == "switched_off"
    assert asked == []  # so it cost nothing
    [line] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert not line.exc_info

    async with session_factory() as session:
        await restart_agent(session, ana, agent)
    assert await run(model)


async def test_stopping_another_agent_changes_nothing(
    ana: User, run: Run, session_factory
) -> None:
    async with session_factory() as session:
        await stop_agent(session, ana, AgentName.CALL_SUMMARY, "Too slow")
    assert await run(model_that(FINISH))


async def test_a_busy_agent_stops_before_its_next_step(
    ana: User, run: Run, session_factory
) -> None:
    async def stop_meanwhile(context: ToolContext, question: PriceQuestion) -> str:
        async with context.session_factory() as session:
            await stop_agent(session, ana, None, "Emergency")
        return "150 dollars"

    answers = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        answers.append(messages)
        return ModelResponse(parts=[ASK_PRICE if len(answers) == 1 else FINISH])

    model = FunctionModel(answer, model_name="gpt-6.2-sol")
    assert await kind_of_failure(run(model, stop_meanwhile)) == "switched_off"
    assert len(answers) == 1
