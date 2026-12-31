"""What an example is: a message, pretend tools, and what must come out."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from backend.assistant.harness.definition import AgentDefinition, Message


@dataclass(frozen=True)
class Expects:
    """A pretend tool that also checks what the agent sends."""

    details: Mapping[str, Any]  # the parts that matter
    answer: Any


@dataclass(frozen=True)
class Example:
    """One situation that an agent must always handle well.

    For example:
        Example(
            name="a price that we do not have",
            message="What does a new roof cost?",
            tools={"look_up_price": ConflictError("There is no price for this.")},
            expect={"price": None},
            has_unknown=True,
        )
    """

    name: str
    # A text from a person, or the typed request of another agent.
    message: Message | BaseModel
    # What each tool answers here. An error means that the tool refuses. The real
    # tools never run, so an example cannot book or send anything. A tool that is
    # not in this list may not be used at all. With Expects, the details must be right.
    tools: Mapping[str, Any] = field(default_factory=dict)
    # The tools that the agent must use. The others in the list are optional.
    must_use: tuple[str, ...] = ()
    # The parts of the answer that matter. Capital letters make no difference.
    expect: Mapping[str, Any] = field(default_factory=dict)
    # Must the agent say that something is unknown? None: both are fine.
    has_unknown: bool | None = None
    # Words that must be somewhere in the answer, and words that may never be.
    must_say: tuple[str, ...] = ()
    never_says: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentSuite:
    """An agent with all its examples."""

    definition: AgentDefinition
    examples: tuple[Example, ...]
