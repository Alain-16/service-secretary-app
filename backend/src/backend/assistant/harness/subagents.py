"""Lets an agent, or a workflow, give work to another agent.

Agents never chat freely. One sends a typed request, and the other one returns a
typed answer. Here we also check who may ask whom (rule A9).
"""

import time
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from pydantic import BaseModel
from pydantic_ai.models import Model
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.harness.definition import (
    AgentDefinition,
    AgentOutput,
    AgentTool,
    Message,
    ToolContext,
)
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.runners.text import run_agent
from backend.business_setup.contract import AgentName
from backend.control.contract import AgentAnswer
from backend.platform.errors import ConflictError

MAX_AGENTS_IN_CHAIN = 3

# A helper stops this long before the agent that asked it. So that agent can still
# give an answer, also when the helper was too slow.
SECONDS_TO_ANSWER = 15


def tool_to_ask(helper: AgentDefinition, description: str) -> AgentTool:
    """Make the tool with which an agent can ask this helper.

    The description tells the model when to ask. For example:
    tools=(tool_to_ask(DOCUMENT_READER, "Read a photo that a customer sent"),)
    """
    if helper.input_type is None:
        raise ValueError(f"{helper.name} has no input_type, so nobody can ask it")

    async def ask(context: ToolContext, request: BaseModel) -> AgentOutput:
        return await ask_helper(context, helper, request)

    return AgentTool(
        name=f"ask_{helper.name}",
        description=description,
        input_type=helper.input_type,
        run=ask,
        # Otherwise ten helpers could start together, each with all the money
        # that is left.
        one_at_a_time=True,
    )


async def ask_helper(
    context: ToolContext, helper: AgentDefinition, request: BaseModel
) -> AgentOutput:
    """Run the helper inside the limits of the agent that asks.

    A ConflictError is not a crash: the agent that asks reads the reason.
    """
    asking = context.run
    assert asking is not None  # run_agent always fills it in
    chain = context.actor.chain
    if helper.name in chain:
        raise ConflictError(f"{helper.name} is already waiting for this work.")
    if len(chain) >= MAX_AGENTS_IN_CHAIN:
        raise ConflictError("Too many agents are already working on this.")

    seconds_left = asking.ends_at - time.monotonic() - SECONDS_TO_ANSWER
    if seconds_left <= 0 or asking.dollars_left <= 0:
        raise ConflictError("There is no time or money left to ask another agent.")
    limits = replace(
        helper.limits,
        max_seconds=min(helper.limits.max_seconds, seconds_left),
        max_dollars=min(helper.limits.max_dollars, asking.dollars_left),
    )
    helper_context = ToolContext(
        agent=helper.name,
        session_factory=context.session_factory,
        asked_by=chain,
        work_id=context.work_id,
        parent=asking,
    )
    message = await write_message(helper, helper_context, request)
    try:
        return await run_agent(
            replace(helper, limits=limits),
            asking.model,
            helper_context,
            message,
        )
    except AgentFailedError as error:
        # The helper's own exception already tells a person about it.
        raise ConflictError(f"{helper.name} could not finish this.") from error


async def work_for_workflow(
    agents: Mapping[AgentName, AgentDefinition],
    model: Model,
    session_factory: async_sessionmaker[AsyncSession],
    name: AgentName,
    request: dict[str, Any],
    work_id: str,
) -> AgentAnswer:
    """Run an agent in the background. See control/workflows/agent_step.py.

    The worker process fills in the first three, and a workflow the others.
    """
    definition = agents[name]
    if definition.input_type is None:
        raise ValueError(f"{name} has no input_type, so nobody can ask it")
    checked = definition.input_type.model_validate(request)
    context = ToolContext(name, session_factory, work_id=work_id)
    message = await write_message(definition, context, checked)
    try:
        output = await run_agent(definition, model, context, message)
    except AgentFailedError as error:
        return AgentAnswer(failure=error.kind)
    return AgentAnswer(output=output.model_dump(mode="json"))


async def write_message(
    definition: AgentDefinition, context: ToolContext, request: BaseModel
) -> Message:
    if definition.prepare is not None:
        return await definition.prepare(context, request)
    return write_request(request)


def write_request(request: BaseModel) -> str:
    return f"Your task, as JSON:\n{request.model_dump_json(indent=2)}"
