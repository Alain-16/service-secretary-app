"""Decides what to do when nobody speaks during a phone call.

A pause never ends a call by itself. We ask twice whether the caller is still there, and
only after that we say goodbye. As soon as the caller says something, it starts again.
"""

import asyncio
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any

from pydantic import BaseModel

from backend.assistant.harness.definition import AgentTool, ToolContext


@dataclass(frozen=True)
class Step:
    after_seconds: float  # how long nobody spoke since the step before it
    note: str | None  # what the agent must do. None: hang up.


STEPS = (
    Step(
        20,
        "The caller has been quiet for a while. In one short sentence, kindly tell them"
        " to take their time, and ask if they are still there.",
    ),
    Step(
        30,
        "The caller is still quiet. In one short sentence, kindly ask again if they can"
        " hear you.",
    ),
    Step(
        40,
        "The caller does not answer any more. In one or two short sentences, say that"
        " you will end the call now, that they can always call again, and goodbye. Do"
        " not say that somebody will call them back.",
    ),
    Step(3, None),
)

# If the caller asked for a moment, we wait longer before the first step.
SECONDS_FOR_A_MOMENT = 75

# How long our sound needs to reach the ear of the caller.
SECONDS_ON_THE_WAY = 0.3


class Silence:
    """Knows how long nobody spoke. The runner tells it what happens in the call."""

    def __init__(self) -> None:
        self.steps_done = 0
        self.caller_speaks = False
        self.needs_a_moment = False
        self.quiet_since = monotonic()

    def caller_starts(self) -> None:
        self.caller_speaks = True
        self.needs_a_moment = False
        self.steps_done = 0

    def caller_stops(self) -> None:
        self.caller_speaks = False
        self.quiet_since = monotonic()

    def agent_speaks_until(self, moment: float) -> None:
        self.quiet_since = max(self.quiet_since, moment)

    def take_step(self) -> Step | None:
        """Return the next step if it is time for it."""
        if self.caller_speaks:
            return None
        step = STEPS[self.steps_done]
        seconds = step.after_seconds
        if self.needs_a_moment and self.steps_done == 0:
            seconds = SECONDS_FOR_A_MOMENT
        if monotonic() - self.quiet_since < seconds:
            return None
        self.steps_done += 1
        self.quiet_since = monotonic()
        return step

    async def wait_until_heard(self) -> None:
        """Wait until the caller heard everything that the agent said."""
        while (seconds := self.quiet_since - monotonic()) > 0:
            await asyncio.sleep(seconds)
        await asyncio.sleep(SECONDS_ON_THE_WAY)


def let_speak_first(tool: AgentTool, silence: Silence) -> AgentTool:
    """The model asks for a tool while its words are still on their way to the caller."""
    if not tool.after_speaking:
        return tool

    async def wait_and_run(context: ToolContext, details: Any) -> Any:
        await silence.wait_until_heard()
        return await tool.run(context, details)

    return replace(tool, run=wait_and_run)


class NoDetails(BaseModel):
    """The model has nothing to fill in."""


def create_moment_tool(silence: Silence) -> AgentTool:
    """Every agent that speaks gets this tool, together with its own tools."""

    async def give_a_moment(_context: ToolContext, _details: NoDetails) -> str:
        silence.needs_a_moment = True
        return "We wait. Say only a few words, such as: of course, take your time."

    return AgentTool(
        name="give_a_moment",
        description=(
            "Use this when the caller asks you to wait, for example to look for a number"
            " or to talk with somebody. We then give them more time."
        ),
        input_type=NoDetails,
        run=give_a_moment,
    )
