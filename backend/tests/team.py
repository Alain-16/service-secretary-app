"""Pretend agents that ask each other for help, for test_teamwork.py."""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from backend.assistant.harness.definition import AgentDefinition, AgentOutput
from backend.business_setup.contract import AgentName


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)


class Answer(AgentOutput):
    text: str


def make_agent(name: AgentName, *tools: Any, **changes: Any) -> AgentDefinition:
    details = {
        "version": "1",
        "instructions": f"You are {name}.",
        "output_type": Answer,
        "tools": tools,
        "input_type": Question,
    }
    return AgentDefinition(name=name, **(details | changes))


def ask(name: AgentName, text: str = "Read the photo") -> ToolCallPart:
    return ToolCallPart(f"ask_{name}", {"text": text})


def say(text: str) -> ToolCallPart:
    return ToolCallPart("final_result", {"text": text, "unknown": []})


Call = ToolCallPart | list[ToolCallPart] | Callable[[], ToolCallPart]


class TeamModel:
    """One pretend model for the whole team. Each agent has its own script.

    received contains what each agent got to read, step by step.
    """

    def __init__(self, tokens: int = 100, **scripts: list[Call]) -> None:
        self.scripts = {name: list(calls) for name, calls in scripts.items()}
        self.received: dict[str, list[str]] = {name: [] for name in scripts}
        self.tokens = tokens
        self.model = FunctionModel(self.answer, model_name="gpt-6.2-sol")

    def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        [name] = [n for n in self.scripts if f"You are {n}." in info.instructions]
        self.received[name].append(str(messages[-1]))
        call = self.scripts[name].pop(0)
        if callable(call):
            call = call()
        return ModelResponse(
            parts=call if isinstance(call, list) else [call],
            usage=RequestUsage(input_tokens=self.tokens),
        )
