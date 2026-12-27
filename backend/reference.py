"""
REFERENCE FILE - for reading only. The application never imports this file.

STEP 4, UNIT 2: Limits and failure
    BLOCK 1: The off switch
    BLOCK 2: Limits, a backup model, and clear failures
    BLOCK 3: The tests

Finish and check one block before you start the next. "FILE" shows a complete
file. "EDIT" shows only what changes in a longer file that you already have.

THE PROBLEM
    An agent works in a loop: ask the model, run a tool, ask again. What if the
    model asks for the same tool forever? Or OpenAI does not answer? Or the agent
    tells customers wrong prices, right now?

THE SOLUTION: BRAKES
    Before every step, our code looks at four things:

        Did a person stop this agent? .... yes --> SWITCHED_OFF
        Too many steps? .................. yes --> LIMIT_REACHED
        Too slow? ........................ yes --> LIMIT_REACHED
        Too expensive? ................... yes --> LIMIT_REACHED
        all no --> do the next step

    And if OpenAI's normal model does not work, a backup model gives this answer.
    If that fails too --> MODEL_UNAVAILABLE

THE MOST IMPORTANT IDEA
    An agent never fails silently. It always stops with an AgentFailedError that
    says WHY. Then the caller can do the right thing: take a message, try again
    later, or ask a person.

NOT YET
    Unit 3 saves every run and puts failures on the exceptions list. These limits
    are for one run. A limit for a whole day needs those records, so until then,
    also set a monthly limit on OpenAI's website.
"""


# =============================================================================
# BLOCK 1 - The off switch
#
# WHY:  If an agent makes mistakes, a person must be able to stop it in seconds,
#       without a programmer.
# WHAT: A table of stops, functions to stop and restart, addresses for the owner's
#       screen, and one check in the gateway.
# HOW:
#   - Why in control/, and not in the harness? Because the gateway must know it too.
#     If the harness has a mistake, the gateway still refuses a stopped agent.
#   - Every administrator may stop, because stopping is always safe. Only an owner
#     or the chosen approver may restart.
#   - "No row" means "running". A stop is a new row, and a restart fills in its last
#     two columns. So we can always see who stopped what, when and why.
#   - Stopping everyone and stopping one agent are separate. If you restart
#     everyone, an agent that was also stopped by itself stays stopped.
#   - In checks.py, the approval comes first. If a person already approved an
#     action, that person's decision counts, also when the agent is stopped now.
# =============================================================================


# -----------------------------------------------------------------------------
# EDIT 1: src/backend/control/models.py
#
# EXISTING. Add Index and text to the import from sqlalchemy:
#
#     from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, func, text
#
# And add this class at the end of the file:
# -----------------------------------------------------------------------------

class AgentStop(Base):
    """A person switched off one agent, or all of them. Rows are never deleted."""

    __tablename__ = "agent_stops"
    __table_args__ = (
        CheckConstraint(
            "(restarted_by IS NULL) = (restarted_at IS NULL)", name="complete_restart"
        ),
        # One active stop for each agent. PostgreSQL normally sees two empty values
        # as different, but here an empty agent means "all", so they are the same.
        Index(
            "one_active_stop",
            "agent",
            unique=True,
            postgresql_where=text("restarted_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent: Mapped[str | None]  # empty means every agent
    note: Mapped[str]
    stopped_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    stopped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Empty while it is stopped.
    restarted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    restarted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# -----------------------------------------------------------------------------
# FILE 1: src/backend/control/off_switch.py
#
# NEW. Its one job: stop agents, restart them, and answer who is stopped.
# -----------------------------------------------------------------------------

"""The off switch: a person can stop one agent, or all of them, at any moment."""

import logging

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import AgentName
from backend.control.models import AgentStop
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.models import User

logger = logging.getLogger(__name__)


async def is_agent_stopped(session: AsyncSession, agent: AgentName) -> bool:
    """Is this agent stopped, or are all agents stopped?"""
    stop = await session.scalar(
        select(AgentStop.id)
        .where(
            AgentStop.restarted_at.is_(None),
            or_(AgentStop.agent.is_(None), AgentStop.agent == agent),
        )
        .limit(1)
    )
    return stop is not None


async def list_active_stops(session: AsyncSession) -> list[AgentStop]:
    return list(
        await session.scalars(select(AgentStop).where(AgentStop.restarted_at.is_(None)))
    )


async def stop_agent(
    session: AsyncSession, user: User, agent: AgentName | None, note: str
) -> None:
    """Stop one agent, or every agent if None. It counts from the next step on."""
    # In an emergency, two people may click at once. The second click changes
    # nothing, and is not an error: the agent is stopped, as they wanted.
    await session.execute(
        insert(AgentStop)
        .values(agent=agent, note=note, stopped_by=user.id)
        .on_conflict_do_nothing()
    )
    await session.commit()
    logger.warning("User %s stopped %s", user.id, agent or "every agent")


async def restart_agent(
    session: AsyncSession, user: User, agent: AgentName | None
) -> None:
    """End one stop. An agent that was also stopped separately stays stopped."""
    if not user.may_approve:
        raise NotAllowedError("Only an owner or the chosen approver can restart.")
    ended = await session.scalar(
        update(AgentStop)
        .where(
            AgentStop.restarted_at.is_(None),
            AgentStop.agent.is_not_distinct_from(agent),
        )
        .values(restarted_by=user.id, restarted_at=func.now())
        .returning(AgentStop.id)
    )
    if ended is None:
        raise ConflictError("This was not stopped. Look at the current list.")
    await session.commit()
    logger.warning("User %s restarted %s", user.id, agent or "every agent")


# -----------------------------------------------------------------------------
# FILE 2: src/backend/control/off_switch_router.py
#
# NEW. The addresses: GET /agents, POST /agents/stop, POST /agents/restart.
# -----------------------------------------------------------------------------

"""API addresses for the off switch."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from backend.business_setup.contract import AgentName
from backend.control.history_router import check_may_read_history
from backend.control.off_switch import list_active_stops, restart_agent, stop_agent
from backend.platform.database import DatabaseSession
from backend.platform.identity.login_cookie import CurrentUser

# Owners and administrators may look and stop, because stopping is always safe.
# Only an owner or the chosen approver may restart, and off_switch.py checks that.
router = APIRouter(
    prefix="/agents",
    tags=["agents"],
    dependencies=[Depends(check_may_read_history)],
)


class StopResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    agent: AgentName | None  # null means every agent
    note: str
    stopped_by: UUID
    stopped_at: datetime


class AgentsOverview(BaseModel):
    running: list[AgentName]
    stops: list[StopResponse]


class RestartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Required, so nobody stops every agent by forgetting it. null means every.
    agent: AgentName | None


class StopRequest(RestartRequest):
    note: str = Field(min_length=1, max_length=1000)


@router.get("")
async def show_agents(session: DatabaseSession) -> AgentsOverview:
    """Show which agents may work now, and who stopped the others."""
    stops = await list_active_stops(session)
    stopped = {stop.agent for stop in stops}
    return AgentsOverview(
        running=[a for a in AgentName if None not in stopped and a not in stopped],
        stops=[StopResponse.model_validate(stop) for stop in stops],
    )


# Both answer with the new overview. So after a restart, the person sees at once
# if an agent is still stopped for another reason.
@router.post("/stop")
async def stop(
    details: StopRequest, user: CurrentUser, session: DatabaseSession
) -> AgentsOverview:
    await stop_agent(session, user, details.agent, details.note)
    return await show_agents(session)


@router.post("/restart")
async def restart(
    details: RestartRequest, user: CurrentUser, session: DatabaseSession
) -> AgentsOverview:
    await restart_agent(session, user, details.agent)
    return await show_agents(session)


# -----------------------------------------------------------------------------
# FILE 3: src/backend/control/contract.py
#
# EXISTING. Changed: is_agent_stopped is new, in the import and in the list.
# -----------------------------------------------------------------------------

from backend.control.gateway.requests import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    Actor,
    AgentActor,
    StaffActor,
)
from backend.control.gateway.submit import submit_action
from backend.control.off_switch import is_agent_stopped

__all__ = [
    "ActionRequest",
    "ActionResult",
    "ActionStatus",
    "Actor",
    "AgentActor",
    "StaffActor",
    "is_agent_stopped",
    "submit_action",
]


# -----------------------------------------------------------------------------
# EDIT 2: src/backend/control/gateway/checks.py
#
# EXISTING. Two changes. Add this import, above "from backend.platform.errors":
#
#     from backend.control.off_switch import is_agent_stopped
#
# And in check_who_decides, find "if isinstance(actor, AgentActor):". Put the two
# lines with "is_agent_stopped" directly below it, so that it becomes:
#
#     if isinstance(actor, AgentActor):
#         if await is_agent_stopped(session, actor.agent):
#             return reject("This agent is switched off.", context)
#         permission = await find_permission(session, request.action, actor.agent)
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# EDIT 3: src/backend/entrypoints/api.py
#
# EXISTING. Two changes. Add this import, above "from backend.entrypoints":
#
#     from backend.control.off_switch_router import router as off_switch_router
#
# And add this line, below app.include_router(exceptions_router):
#
#     app.include_router(off_switch_router)
# -----------------------------------------------------------------------------


# =============================================================================
# STEP: make the table
#
#     uv run alembic revision --autogenerate -m "add agent stops"
#     uv run alembic upgrade head
#
# CHECK BLOCK 1
#
#     uv run ruff check
#     uv run alembic check
#     uv run pytest
#
# Expected: no mistakes, "No new upgrade operations detected.", and 202 passed.
# =============================================================================


# =============================================================================
# BLOCK 2 - Limits, a backup model, and clear failures
#
# WHY:  One run must never cost 50 dollars or take an hour.
# WHAT: Normal limits for every agent: 10 steps, 2 minutes, 10 cents. An agent that
#       really needs more, such as document_reader, gets its own numbers.
# HOW:  In text.py, run_agent is now short: it calls run_steps, and turns every
#       problem into an AgentFailedError. run_steps contains the loop.
#
#       Look at "async for _next_step in run". Pydantic AI gives us each step just
#       BEFORE it happens. That is the moment to look at the off switch.
#
# THREE DETAILS THAT ARE EASY TO MISS
#   1. The price. The library knows the prices of models. For a model that it does
#      not know, it only prints a warning, and our limit would do nothing. So we
#      stop the run ourselves.
#   2. max_retries=0 in models.py. OpenAI's library normally tries three times. With
#      30 seconds each, a customer would wait 90 seconds before the backup starts.
#   3. The backup is also from OpenAI. It helps when one model is too busy or was
#      removed. If all of OpenAI is down, the agent stops with MODEL_UNAVAILABLE. A
#      second company would solve that, but it would also see customers' details. So
#      that is a decision for the owner, not for us.
#
# WHAT IF TIME IS UP IN THE MIDDLE OF AN ACTION?
#       Then the gateway's record stays on "running". The timer from step 3 finds it
#       after 10 minutes, and a person checks what really happened.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 4: src/backend/assistant/harness/failures.py
#
# NEW. It is not a part of text.py, because the voice agent will use it too.
# -----------------------------------------------------------------------------

"""How an agent can fail, so that the caller knows what to do next."""

from enum import StrEnum

from backend.business_setup.contract import AgentName


class FailureKind(StrEnum):
    SWITCHED_OFF = "switched_off"  # a person stopped this agent
    LIMIT_REACHED = "limit_reached"  # too many steps, too slow or too expensive
    MODEL_UNAVAILABLE = "model_unavailable"  # OpenAI did not answer, twice
    BAD_ANSWER = "bad_answer"  # the model kept making mistakes
    BROKEN = "broken"  # a mistake in our own code, or in a tool


class AgentFailedError(Exception):
    """The agent gave no usable answer. The details are in the logs."""

    def __init__(self, agent: AgentName, kind: FailureKind) -> None:
        super().__init__(f"{agent} could not finish: {kind}")
        self.agent = agent
        self.kind = kind


# -----------------------------------------------------------------------------
# FILE 5: src/backend/assistant/harness/definition.py
#
# EXISTING. Changed: the import of Decimal, the class AgentLimits, and the last
# line of AgentDefinition.
# -----------------------------------------------------------------------------

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.business_setup.contract import AgentName


class AgentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unknown: list[str] = Field(
        description="What you could not find or are not sure about. Empty if nothing."
    )


Output = TypeVar("Output", bound=AgentOutput)


@dataclass(frozen=True)
class ToolContext:
    agent: AgentName
    session_factory: async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    input_type: type[BaseModel]
    run: Callable[[ToolContext, Any], Awaitable[Any]]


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
    max_dollars: Decimal = Decimal("0.10")


@dataclass(frozen=True)
class AgentDefinition(Generic[Output]):
    name: AgentName
    version: str
    instructions: str
    output_type: type[Output]
    tools: tuple[AgentTool, ...] = ()
    limits: AgentLimits = AgentLimits()


# -----------------------------------------------------------------------------
# EDIT 4: src/backend/platform/settings.py
#
# EXISTING. Add this below text_model, inside the class:
# -----------------------------------------------------------------------------

    # Used for one answer when the normal model does not work.
    backup_model: str = "gpt-6.1-terra"


# -----------------------------------------------------------------------------
# FILE 6: src/backend/assistant/harness/models.py
#
# EXISTING. Changed: it now makes two models, and our own connection to OpenAI.
# -----------------------------------------------------------------------------

"""Connects to the company that runs the AI model."""

from openai import AsyncOpenAI
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.providers.openai import OpenAIProvider

from backend.platform.settings import Settings


def create_text_model(settings: Settings) -> Model:
    """Return the model for text, with a backup. It connects when an agent runs."""
    if settings.openai_api_key is None:
        raise RuntimeError("Set OPENAI_API_KEY in .env to use the agents")

    client = AsyncOpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        # Do not try the same model again. The backup is our second attempt, and a
        # customer is waiting.
        max_retries=0,
    )
    normal, backup = (
        OpenAIResponsesModel(
            name,
            provider=OpenAIProvider(openai_client=client),
            # By default, OpenAI keeps every request, so that you can look it up in
            # their website. Ours contain customers' details, so we say no.
            settings=OpenAIResponsesModelSettings(openai_store=False),
        )
        for name in (settings.text_model, settings.backup_model)
    )
    return FallbackModel(normal, backup)


# -----------------------------------------------------------------------------
# FILE 7: src/backend/assistant/harness/runners/text.py
#
# EXISTING. Changed: everything between the imports and adapt_tool.
# -----------------------------------------------------------------------------

"""Runs one agent once, with text. Only this file knows how Pydantic AI works."""

import logging

import pydantic_ai
from pydantic_ai import (
    Agent,
    FallbackExceptionGroup,
    ModelAPIError,
    RunContext,
    RunTimedOut,
    Tool,
    ToolFailed,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
)
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from backend.assistant.harness.context import build_instructions
from backend.assistant.harness.definition import (
    AgentDefinition,
    AgentTool,
    Output,
    ToolContext,
)
from backend.assistant.harness.failures import AgentFailedError, FailureKind
from backend.control.contract import is_agent_stopped
from backend.platform.errors import ConflictError, NotAllowedError

logger = logging.getLogger(__name__)

# Pydantic AI prints an advertisement at the start, and then looks on the internet
# for updates every day. A client's server should do neither.
pydantic_ai.BANNER_ENABLED = False

# If an answer has the wrong form, the model hears what is wrong and gets one
# more chance. After that a person is better than a third attempt.
SECOND_CHANCES = 1


class SwitchedOffError(Exception):
    """A person stopped this agent."""


async def run_agent(
    definition: AgentDefinition[Output],
    model: Model,
    context: ToolContext,
    message: str,
) -> Output:
    """Give the agent one message, and return its checked answer.

    If anything goes wrong, it raises an AgentFailedError that says what kind of
    problem it was. It never fails silently.
    """
    try:
        return await run_steps(definition, model, context, message)
    except Exception as error:
        kind = find_failure_kind(error)
        logger.error(
            "Agent %s %s failed: %s",
            definition.name,
            definition.version,
            kind,
            # The technical details. Not needed when a person stopped it.
            exc_info=kind is not FailureKind.SWITCHED_OFF,
        )
        raise AgentFailedError(definition.name, kind) from error


async def run_steps(
    definition: AgentDefinition[Output],
    model: Model,
    context: ToolContext,
    message: str,
) -> Output:
    """The loop: ask the model, run the tool that it wants, and ask again."""
    limits = definition.limits
    agent = Agent(
        model,
        name=definition.name,
        instructions=build_instructions(definition),
        deps_type=ToolContext,
        tools=[adapt_tool(tool) for tool in definition.tools],
        output_type=definition.output_type,
        retries=SECOND_CHANCES,
    )
    async with agent.iter(
        message,
        deps=context,
        timeout=limits.max_seconds,
        model_settings=ModelSettings(timeout=limits.seconds_per_answer),
        usage_limits=UsageLimits(
            request_limit=limits.max_steps, cost_limit=limits.max_dollars
        ),
    ) as run:
        # We get each step just before it happens, so we can still stop it.
        async for _next_step in run:
            await check_off_switch(context)
            if run.usage.requests > 0 and run.usage.cost is None:
                # Without a price, the library would ignore our limit.
                raise UsageLimitExceeded("The price of this model is unknown")
    return run.result.output


async def check_off_switch(context: ToolContext) -> None:
    async with context.session_factory() as session:
        if await is_agent_stopped(session, context.agent):
            raise SwitchedOffError


def find_failure_kind(error: Exception) -> FailureKind:
    if isinstance(error, SwitchedOffError):
        return FailureKind.SWITCHED_OFF
    if isinstance(error, (UsageLimitExceeded, RunTimedOut)):
        return FailureKind.LIMIT_REACHED
    # A group contains the errors of both models: the normal one and the backup.
    if isinstance(error, (ModelAPIError, FallbackExceptionGroup)):
        return FailureKind.MODEL_UNAVAILABLE
    if isinstance(error, UnexpectedModelBehavior):
        return FailureKind.BAD_ANSWER
    return FailureKind.BROKEN


def adapt_tool(tool: AgentTool) -> Tool[ToolContext]:
    """Turn our description of a tool into one that Pydantic AI understands."""

    async def call(context: RunContext[ToolContext], details: object) -> object:
        try:
            return await tool.run(context.deps, details)
        except (ConflictError, NotAllowedError) as error:
            # Not a crash, but an answer. The model gets the reason.
            raise ToolFailed(str(error)) from error

    # Pydantic AI looks at this type to tell the model which details to send, and
    # to check them. So a wrong input never reaches the tool.
    call.__annotations__["details"] = tool.input_type
    return Tool(call, name=tool.name, description=tool.description)


# =============================================================================
# CHECK BLOCK 2
#
#     uv run ruff check
#     uv run python -c "import backend.assistant.harness.runners.text, backend.assistant.harness.models"
#     uv run pytest tests/test_architecture.py
#
# Expected: no mistakes, no output from the second command, and 2 passed.
# Do not run test_harness.py yet. It still expects the old code, and Block 3
# changes it.
# =============================================================================


# =============================================================================
# BLOCK 3 - The tests
#
# WHY:  Brakes that nobody tried are not brakes.
# WHAT: test_harness.py changes a little. Two new files try the limits and the off
#       switch.
# HOW:  In test_limits.py, model_that(...) is a pretend model that repeats its last
#       call forever, exactly like an agent that is stuck. Its name is the name of a
#       real model, so the library can calculate a real price.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 8: tests/test_harness.py
#
# EXISTING. Changed: some imports, the fixture leave_the_agents_on, the name of
# the pretend model, and the test of the real model.
# -----------------------------------------------------------------------------

"""The harness, tried with a pretend model that follows a script."""

from collections.abc import Callable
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
from backend.assistant.harness.runners import text
from backend.assistant.harness.runners.text import run_agent
from backend.business_setup.contract import AgentName
from backend.platform.errors import NotAllowedError
from backend.platform.settings import Settings

pytestmark = pytest.mark.anyio

# No test here needs the database. test_limits.py tries the off switch.
CONTEXT = ToolContext(AgentName.RECEPTIONIST, session_factory=None)  # type: ignore[arg-type]
ANSWER = {
    "service": "drain cleaning",
    "is_urgent": True,
    "price": "150 dollars",
    "unknown": [],
}


@pytest.fixture(autouse=True)
def leave_the_agents_on(monkeypatch: pytest.MonkeyPatch) -> None:
    async def do_nothing(context: ToolContext) -> None:
        pass

    monkeypatch.setattr(text, "check_off_switch", do_nothing)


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


async def run(script: ScriptedModel, definition=SORTER) -> SortedMessage:
    return await run_agent(definition, script.model, CONTEXT, "My drain is blocked!")


async def test_an_agent_uses_its_tool_and_answers() -> None:
    script = ScriptedModel(("look_up_price", {"service": "Drain cleaning"}), final())
    answer = await run(script)
    assert answer == SortedMessage(**ANSWER)
    assert "My drain is blocked!" in script.received[0]
    assert "150 dollars" in script.received[1]


async def test_the_model_sees_the_rules_and_only_its_own_tools() -> None:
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
    mistake: dict[str, Any], message: str
) -> None:
    script = ScriptedModel(final(**mistake), final())
    assert (await run(script)).is_urgent is True
    assert message in script.received[1]

    with pytest.raises(AgentFailedError):
        await run(ScriptedModel(final(**mistake), final(**mistake), final()))


async def test_an_answer_must_say_what_is_unknown() -> None:
    forgot = {name: value for name, value in ANSWER.items() if name != "unknown"}
    script = ScriptedModel(("final_result", forgot), final(unknown=["address"]))
    assert (await run(script)).unknown == ["address"]
    assert "unknown" in script.received[1]


@pytest.mark.parametrize("details", [{}, {"service": ""}, {"service": "x", "vip": 1}])
async def test_a_wrong_tool_input_never_reaches_the_tool(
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


async def test_a_tool_receives_our_context() -> None:
    received = []

    async def remember(context: ToolContext, question: PriceQuestion) -> str:
        received.append(context)
        return "150 dollars"

    call = ("look_up_price", {"service": "drain cleaning"})
    await run(ScriptedModel(call, final()), with_tool(remember))
    assert received == [CONTEXT]


async def test_a_refusal_is_an_answer_and_not_a_crash() -> None:
    call = ("look_up_price", {"service": "roof repair"})
    script = ScriptedModel(call, final(price=None, unknown=["price"]))
    assert (await run(script)).price is None
    assert "There is no price for roof repair." in script.received[1]

    async def refuse(context: ToolContext, question: PriceQuestion) -> str:
        raise NotAllowedError("You may not see prices.")

    script = ScriptedModel(call, final(price=None))
    await run(script, with_tool(refuse))
    assert "You may not see prices." in script.received[1]


async def test_a_broken_tool_stops_the_agent(caplog: pytest.LogCaptureFixture) -> None:
    async def crash(context: ToolContext, question: PriceQuestion) -> str:
        raise RuntimeError("The price list is broken")

    call = ("look_up_price", {"service": "drain cleaning"})
    with pytest.raises(AgentFailedError) as failure:
        await run(ScriptedModel(call, final()), with_tool(crash))
    assert "price list" not in str(failure.value)  # details belong in the logs
    assert "The price list is broken" in caplog.text


async def test_a_tool_that_the_agent_does_not_have() -> None:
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


async def test_tests_cannot_use_a_real_model() -> None:
    model = create_text_model(Settings(openai_api_key=SecretStr("pretend")))
    with pytest.raises(AgentFailedError) as failure:
        await run_agent(SORTER, model, CONTEXT, "Hello")
    assert "ALLOW_MODEL_REQUESTS" in str(failure.value.__cause__)


# -----------------------------------------------------------------------------
# FILE 9: tests/test_limits.py
#
# NEW.
# -----------------------------------------------------------------------------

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


# -----------------------------------------------------------------------------
# FILE 10: tests/test_off_switch.py
#
# NEW.
# -----------------------------------------------------------------------------

"""The off switch: who may use it, and what the gateway does."""

import asyncio

import pytest
from conftest import Login
from httpx2 import AsyncClient
from sqlalchemy import func, select
from test_approvals import REFUND, ana, choose, id_of  # noqa: F401
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    count_visits,
    owner,
    register,
    submit,
)

from backend.control.contract import StaffActor
from backend.control.models import AgentStop
from backend.platform.identity.models import Role, User

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

ALL = {"agent": None, "note": "Something is wrong"}
RECEPTIONIST = {"agent": "receptionist", "note": "It gave wrong prices"}


async def test_the_overview_shows_what_really_runs(ana: AsyncClient) -> None:
    before = (await ana.get("/agents")).json()
    assert (len(before["running"]), before["stops"]) == (7, [])

    one = (await ana.post("/agents/stop", json=RECEPTIONIST)).json()
    assert len(one["running"]) == 6
    assert "receptionist" not in one["running"]
    [stop] = one["stops"]
    assert (stop["note"], stop["stopped_by"]) == (
        RECEPTIONIST["note"],
        await id_of(ana),
    )

    everyone = (await ana.post("/agents/stop", json=ALL)).json()
    assert everyone["running"] == []
    # The receptionist was stopped separately, so it stays stopped.
    after = (await ana.post("/agents/restart", json={"agent": None})).json()
    assert len(after["running"]) == 6
    assert [stop["agent"] for stop in after["stops"]] == ["receptionist"]


async def test_five_people_stopping_at_once(ana: AsyncClient, session_factory) -> None:
    answers = await asyncio.gather(
        *(ana.post("/agents/stop", json=ALL) for _ in range(5))
    )
    assert {answer.status_code for answer in answers} == {200}
    async with session_factory() as session:
        count = select(func.count()).select_from(AgentStop)
        assert await session.scalar(count) == 1

    assert (await ana.post("/agents/restart", json={"agent": None})).is_success
    again = await ana.post("/agents/restart", json={"agent": None})
    assert again.status_code == 409


async def test_who_may_stop_and_restart(
    ana: AsyncClient, login: Login, visitor: AsyncClient
) -> None:
    carol = await login("carol@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert (await tom.get("/agents")).status_code == 403
    assert (await tom.post("/agents/stop", json=ALL)).status_code == 403

    # Every administrator may stop. Restarting needs more trust.
    assert (await carol.post("/agents/stop", json=ALL)).status_code == 200
    restart = {"agent": None}
    assert (await carol.post("/agents/restart", json=restart)).status_code == 403
    await choose(ana, await id_of(carol))
    assert (await carol.post("/agents/restart", json=restart)).status_code == 200


@pytest.mark.parametrize("details", [{"note": "x"}, {"agent": None, "note": " "}])
async def test_stopping_needs_an_agent_and_a_note(
    ana: AsyncClient, details: dict
) -> None:
    assert (await ana.post("/agents/stop", json=details)).status_code == 422
    assert (await ana.get("/agents")).json()["stops"] == []


async def test_the_gateway_refuses_a_stopped_agent(
    ana: AsyncClient, owner: User, submit: Submit, count_visits
) -> None:
    waiting = await submit(**REFUND)
    await ana.post("/agents/stop", json=RECEPTIONIST)

    # Even an action that the owner allowed.
    result = await submit()
    assert (result.status, result.reason) == (
        "rejected",
        "This agent is switched off.",
    )
    assert await count_visits() == 0
    # People can still work, and still decide about what was already asked.
    dispatcher = StaffActor(owner.id, Role.DISPATCHER)
    assert (await submit(dispatcher)).status == "confirmed"
    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "confirmed"


# =============================================================================
# CHECK BLOCK 3
#
#     uv run ruff check
#     uv run ruff format
#     uv run pytest tests/test_harness.py tests/test_limits.py tests/test_off_switch.py
#     uv run pytest
#
# Expected: 33 passed, and then 220 passed.
#
# BREAK IT ON PURPOSE
#   In runners/text.py, delete the line "await check_off_switch(context)" and run
#   test_limits.py again. The stopped agent now simply continues. Put it back.
# =============================================================================
