"""What an agent is, and what its tools receive."""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from typing import Any, Generic, Protocol, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.business_setup.contract import AgentName, Voice
from backend.control.contract import AgentActor, RunDetails


class AgentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unknown: list[str] = Field(
        description="What you could not find or are not sure about. Empty if nothing."
    )


Output = TypeVar("Output", bound=AgentOutput)


@dataclass(frozen=True)
class AgentLimits:
    """When we stop an agent. These normal values can be changed for one agent."""

    # Every question to the model is one step.
    max_steps: int = 10
    # Twice this time must fit in max_seconds: once for the normal model, and once
    # for the backup.
    seconds_per_answer: float = 30
    max_seconds: float = 120
    # We know the price only after an answer, so the last one can go over it.
    # What other agents cost while they help this one counts too.
    max_dollars: Decimal = Decimal("0.10")


@dataclass
class CurrentRun:
    """What the harness knows about a run that is busy. Tools do not need it."""

    id: UUID
    model: Any  # a model of Pydantic AI, but only the runners may import that
    ends_at: float  # on the clock of time.monotonic()
    max_dollars: Decimal
    details: RunDetails
    helpers_dollars: Decimal = Decimal(0)  # what the agents that it asked cost

    @property
    def dollars_left(self) -> Decimal:
        own = self.details.dollars or Decimal(0)
        return self.max_dollars - own - self.helpers_dollars


@dataclass(frozen=True)
class ToolContext:
    """Our own facts for a tool. The model cannot see or change them (rule A2)."""

    agent: AgentName
    session_factory: async_sessionmaker[AsyncSession]
    # The agents that asked for this work, the first one first.
    asked_by: tuple[AgentName, ...] = ()
    # Stays the same if the work is done again after a crash. A tool that acts
    # puts it in the key of its ActionRequest, so nothing happens twice.
    work_id: str = field(default_factory=lambda: str(uuid4()))
    # Filled in by the harness.
    parent: CurrentRun | None = None
    run: CurrentRun | None = None

    @property
    def actor(self) -> AgentActor:
        """Who asks, for the gateway."""
        return AgentActor(self.agent, self.asked_by)


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    input_type: type[BaseModel]
    run: Callable[[ToolContext, Any], Awaitable[Any]]
    # The model may ask for several tools at once. True means: not this one.
    one_at_a_time: bool = False
    # Only for an agent that speaks. True means: first the caller must have heard what
    # the agent said before it asked for this tool.
    after_speaking: bool = False


@dataclass(frozen=True)
class PdfFile:
    """Pages that the model must look at, such as a scan."""

    content: bytes = field(repr=False)
    # A short code of the content, so a changed file is a different PdfFile.
    code: str = field(init=False)

    def __post_init__(self) -> None:
        # The normal way to fill in a field of a frozen class.
        object.__setattr__(self, "code", sha256(self.content).hexdigest()[:16])


# What an agent receives: a text, or a text together with files.
Message = str | tuple[str | PdfFile, ...]


@dataclass(frozen=True)
class AgentDefinition(Generic[Output]):
    name: AgentName
    version: str
    instructions: str
    output_type: type[Output]
    tools: tuple[AgentTool, ...] = ()
    limits: AgentLimits = AgentLimits()
    # What other agents and workflows must send. Empty for an agent that only
    # talks with people.
    input_type: type[BaseModel] | None = None
    # Turns a request into a message, if the request alone is not enough. For
    # example: it contains the ID of a document, and the agent needs the pages.
    prepare: Callable[[ToolContext, Any], Awaitable[Message]] | None = None
    check: Callable[[Any], str | None] | None = None


# --- For agents that speak ----------------------------------------------------


@dataclass(frozen=True)
class SpokenAgent:
    """An agent that talks with a person. We make a new one for every call.

    It has no output_type, because its answer is what the caller hears. It has no
    limits either: a call lasts as long as the caller needs.
    """

    name: AgentName
    version: str
    instructions: str
    voice: Voice
    opening: str  # what it must do as soon as the caller is on the line
    tools: tuple[AgentTool, ...] = ()
    # Our own check of everything that it said. It returns what the agent must
    # correct, or None. The caller has already heard it.
    check: Callable[[str], str | None] | None = None


@dataclass(frozen=True)
class SpokenLine:
    by_agent: bool  # False: the caller said it
    text: str


class PhoneLine(Protocol):
    """Where the sound comes from and goes to: a phone, or a microphone in a test.

    A Protocol is a description. Every class with these four methods fits. The sound
    is PCM: 24,000 numbers for each second, and each number is 2 bytes.
    """

    def listen(self) -> AsyncIterator[bytes]:
        """Yield what the caller says. It stops when the caller hangs up."""
        ...

    async def play(self, sound: bytes) -> None:
        """Let the caller hear this, after what they are hearing now."""
        ...

    async def stop_playing(self) -> None:
        """The caller interrupts us. Forget the sound that they did not hear yet."""
        ...

    async def hang_up(self) -> None:
        """End the call. After this, "listen" stops."""
        ...
