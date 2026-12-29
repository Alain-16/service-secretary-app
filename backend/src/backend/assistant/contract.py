from dataclasses import replace
from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.agents.receptionist.agent import (
    RECEPTIONIST,
    ConversationMessage,
    OwnerNote,
    Reply,
    Turn,
)
from backend.assistant.agents.receptionist.prices import check_prices
from backend.assistant.harness.definition import ToolContext
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.runners.text import run_agent
from backend.assistant.harness.subagents import write_request

__all__ = [
    "ConversationMessage",
    "OwnerNote",
    "Reply",
    "Turn",
    "ask_receptionist",
]


async def ask_receptionist(
    session_factory: async_sessionmaker[AsyncSession],
    model: Any,
    turn: Turn,
    work_id: str,
) -> Reply | None:

    receptionist = replace(RECEPTIONIST, check=partial(check_prices, turn.rules))
    context = ToolContext(RECEPTIONIST.name, session_factory, work_id=work_id)
    try:
        return await run_agent(receptionist, model, context, write_request(turn))
    except AgentFailedError:
        return None
