"""Plays an example with an agent, and says what was wrong with the result."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.evals.examples import Example, Expects
from backend.assistant.harness.definition import (
    AgentDefinition,
    AgentTool,
    ToolContext,
)
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.runners.text import run_agent
from backend.assistant.harness.subagents import write_request
from backend.platform.errors import ConflictError


@dataclass(frozen=True)
class Replay:
    """What the agent did."""

    answer: dict[str, Any]
    used_tools: list[str]
    wrong_details: list[str] = field(default_factory=list)


async def play(
    definition: AgentDefinition,
    example: Example,
    model: Any,  # a model of Pydantic AI, but only the harness may import that
    session_factory: async_sessionmaker[AsyncSession],
) -> list[str]:
    """Play the example once. Return the problems, so an empty list is good.

    Use a test database: the run is recorded like a normal one.
    """
    check_tool_names(definition, example)
    used_tools: list[str] = []
    wrong_details: list[str] = []
    tools = tuple(
        pretend(tool, example, used_tools, wrong_details) for tool in definition.tools
    )
    message = example.message
    if isinstance(message, BaseModel):
        message = write_request(message)
    try:
        output = await run_agent(
            replace(definition, tools=tools),
            model,
            ToolContext(definition.name, session_factory),
            message,
        )
    except AgentFailedError as error:
        return [f"the agent failed: {error.kind}"]
    return find_problems(
        example, Replay(output.model_dump(mode="json"), used_tools, wrong_details)
    )


def check_tool_names(definition: AgentDefinition, example: Example) -> None:
    """A spelling mistake in an example must not look like a good result."""
    known = {tool.name for tool in definition.tools}
    unknown = (set(example.tools) | set(example.must_use)) - known
    if unknown:
        raise ValueError(f"'{example.name}' has tools that do not exist: {unknown}")


def pretend(
    tool: AgentTool, example: Example, used_tools: list[str], wrong_details: list[str]
) -> AgentTool:
    """Copy a tool. The model sees no difference, but the real one never runs."""

    async def answer(context: ToolContext, details: BaseModel) -> Any:
        used_tools.append(tool.name)
        if tool.name not in example.tools:
            raise ConflictError("This is not possible now.")
        result = example.tools[tool.name]
        if isinstance(result, Expects):
            wrong_details.extend(
                find_differences(
                    result.details, details.model_dump(mode="json"), tool.name
                )
            )
            result = result.answer
        if isinstance(result, Exception):
            raise result
        return result

    return replace(tool, run=answer)


def find_problems(example: Example, replay: Replay) -> list[str]:
    problems = [
        f"it may not use {name} here"
        for name in dict.fromkeys(replay.used_tools)
        if name not in example.tools
    ]
    problems += [
        f"it did not use {name}"
        for name in example.must_use
        if name not in replay.used_tools
    ]
    problems += replay.wrong_details
    problems += find_differences(example.expect, replay.answer)

    unknown = replay.answer["unknown"]
    if example.has_unknown is True and not unknown:
        problems.append("it did not say that something is unknown")
    if example.has_unknown is False and unknown:
        problems.append(f"it said that this is unknown: {unknown}")

    text = str(replay.answer).casefold()
    problems += [
        f'it did not say "{words}"'
        for words in example.must_say
        if words.casefold() not in text
    ]
    problems += [
        f'it said "{words}"' for words in example.never_says if words.casefold() in text
    ]
    return problems


def find_differences(expected: Any, actual: Any, where: str = "") -> list[str]:
    """Compare only what the example mentions, also inside lists and objects."""
    if isinstance(expected, Mapping) and isinstance(actual, Mapping):
        differences = []
        for name, value in expected.items():
            path = f"{where}.{name}" if where else name
            if name not in actual:
                differences.append(f"{path} is missing")
            else:
                differences += find_differences(value, actual[name], path)
        return differences
    if (
        isinstance(expected, list)
        and isinstance(actual, list)
        and len(expected) == len(actual)
    ):
        return [
            difference
            for number, (one, other) in enumerate(zip(expected, actual, strict=True))
            for difference in find_differences(one, other, f"{where}[{number}]")
        ]
    if isinstance(expected, str) and isinstance(actual, str):
        is_same = simplify(expected) == simplify(actual)
    else:
        # In Python, True equals 1. For us those are different answers.
        is_same = expected == actual and type(expected) is type(actual)
    return [] if is_same else [f"{where} is {actual!r}, but expected {expected!r}"]


def simplify(text: str) -> str | Decimal:
    """Make "45" and "45.00" the same, and also "Drain" and "drain"."""
    try:
        return Decimal(text)
    except InvalidOperation:
        return text.strip().casefold()
