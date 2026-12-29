"""Runs one agent once, with text. Only this file knows how Pydantic AI works."""

import logging
import time
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pydantic_ai
from pydantic_ai import (
    Agent,
    BinaryContent,
    FallbackExceptionGroup,
    ModelAPIError,
    ModelRetry,
    RunContext,
    RunTimedOut,
    Tool,
    ToolFailed,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
)
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.run import AgentRun
from pydantic_ai.settings import ModelSettings

from backend.assistant.harness.context import build_instructions
from backend.assistant.harness.definition import (
    AgentDefinition,
    AgentTool,
    CurrentRun,
    Message,
    Output,
    PdfFile,
    ToolContext,
)
from backend.assistant.harness.failures import AgentFailedError, FailureKind
from backend.control.contract import (
    RunDetails,
    finish_run,
    is_agent_stopped,
    start_run,
)
from backend.platform.errors import ConflictError, NotAllowedError

logger = logging.getLogger(__name__)

pydantic_ai.BANNER_ENABLED = False

SECOND_CHANCES = 1

# For these we log only the name of the problem. A person caused the first. The
# details of the second are the answer itself, which can contain what a customer
# said.
WITHOUT_DETAILS = {
    FailureKind.SWITCHED_OFF,
    FailureKind.BAD_ANSWER,
}


class SwitchedOffError(Exception):
    """A person stopped this agent."""


async def run_agent(
    definition: AgentDefinition[Output],
    model: Model,
    context: ToolContext,
    message: Message,
) -> Output:
    """Give the agent one message, and return its checked answer.

    If anything goes wrong, it raises an AgentFailedError that says what kind of
    problem it was. It never fails silently. Every run is saved, also a failed one.
    """
    details = RunDetails()
    run_id = None
    try:
        run_id = await start_run(
            context.session_factory,
            definition.name,
            definition.version,
            definition.limits.max_seconds,
            definition.limits.max_dollars,
            context.work_id,
            parent_id=context.parent.id if context.parent else None,
        )
        context = replace(
            context,
            run=CurrentRun(
                id=run_id,
                model=model,
                ends_at=time.monotonic() + definition.limits.max_seconds,
                max_dollars=definition.limits.max_dollars,
                details=details,
            ),
        )
        answer = await run_steps(definition, model, context, message)
    except Exception as error:
        kind = find_failure_kind(error)
        logger.error(
            "Agent %s %s failed: %s",
            definition.name,
            definition.version,
            kind,
            exc_info=kind not in WITHOUT_DETAILS,
        )
        await save_end(context, run_id, details, kind)
        raise AgentFailedError(definition.name, kind) from error
    finally:
        if context.parent is not None:
            add_cost_to_parent(context.parent, context.run)
    await save_end(context, run_id, details, None)
    return answer


def add_cost_to_parent(parent: CurrentRun, run: CurrentRun | None) -> None:
    """The cost of a helper counts for the agent that asked, and so on upwards."""
    if run is None:
        return  # it never started
    own = run.details.dollars
    # Without a known price, count the most that it could be.
    total = run.max_dollars if own is None else own + run.helpers_dollars
    parent.helpers_dollars += total


async def save_end(
    context: ToolContext,
    run_id: UUID | None,
    details: RunDetails,
    failure: FailureKind | None,
) -> None:
    """Save the result. If that fails, the caller still gets the answer.

    The run then stays open, and the timer gives it to a person.
    """
    if run_id is None:
        return
    try:
        await finish_run(context.session_factory, run_id, details, failure)
    except Exception:
        logger.exception("Run %s could not be saved", run_id)


async def run_steps(
    definition: AgentDefinition[Output],
    model: Model,
    context: ToolContext,
    message: Message,
) -> Output:
    """The loop: ask the model, run the tool that it wants, and ask again."""
    limits = definition.limits
    details = context.run.details
    agent = Agent(
        model,
        name=definition.name,
        instructions=build_instructions(definition),
        deps_type=ToolContext,
        tools=[adapt_tool(tool, details) for tool in definition.tools],
        output_type=definition.output_type,
        retries=SECOND_CHANCES,
    )
    if definition.check is not None:

        @agent.output_validator
        def check_answer(answer: Output) -> Output:
            problem = definition.check(answer)
            if problem is not None:
                raise ModelRetry(problem)
            return answer

    async with agent.iter(
        adapt_message(message),
        deps=context,
        timeout=limits.max_seconds,
        model_settings=ModelSettings(timeout=limits.seconds_per_answer),
        usage_limits=UsageLimits(
            request_limit=limits.max_steps, cost_limit=limits.max_dollars
        ),
    ) as run:
        try:
            # We get each step just before it happens, so we can still stop it.
            async for _next_step in run:
                write_down_usage(run, details)
                await check_off_switch(context)
                if details.dollars is None:
                    # Without a price, the library would ignore our limit.
                    raise UsageLimitExceeded("The price of this model is unknown")
                if context.run.dollars_left < 0:
                    # The library does not know what the helpers cost.
                    raise UsageLimitExceeded("This and its helpers cost too much")
        finally:
            # "finally" also runs after an error, so a failed run has a cost too.
            write_down_usage(run, details)
    return run.result.output


def adapt_message(message: Message) -> str | list[str | BinaryContent]:
    if isinstance(message, str):
        return message
    return [
        BinaryContent(part.content, media_type="application/pdf")
        if isinstance(part, PdfFile)
        else part
        for part in message
    ]


def write_down_usage(run: AgentRun, details: RunDetails) -> None:
    usage = run.usage
    details.steps = usage.requests
    details.input_tokens = usage.input_tokens
    details.output_tokens = usage.output_tokens
    details.dollars = usage.cost if usage.requests > 0 else Decimal(0)
    answered_by = [
        message.model_name
        for message in run.all_messages()
        if isinstance(message, ModelResponse) and message.model_name
    ]
    details.models = list(dict.fromkeys(answered_by))  # each name once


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


def adapt_tool(tool: AgentTool, run_details: RunDetails) -> Tool[ToolContext]:
    """Turn our description of a tool into one that Pydantic AI understands."""

    async def call(context: RunContext[ToolContext], details: object) -> object:
        # Only the name, and not the input: that can contain a customer's details.
        record = {"tool": tool.name, "outcome": "failed"}
        run_details.tool_calls.append(record)
        started = time.monotonic()
        try:
            result = await tool.run(context.deps, details)
            record["outcome"] = "done"
            return result
        except (ConflictError, NotAllowedError) as error:
            # Not a crash, but an answer. The model gets the reason.
            record["outcome"] = "refused"
            raise ToolFailed(str(error)) from error
        finally:
            record["seconds"] = round(time.monotonic() - started, 2)

    # Pydantic AI looks at this type to tell the model which details to send, and
    # to check them. So a wrong input never reaches the tool.
    call.__annotations__["details"] = tool.input_type
    return Tool(
        call,
        name=tool.name,
        description=tool.description,
        sequential=tool.one_at_a_time,
    )
