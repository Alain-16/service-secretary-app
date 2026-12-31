from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.assistant.agents.receptionist.agent import (
    RECEPTIONIST,
    ConversationMessage,
    OwnerNote,
    Reply,
    Turn,
)
from backend.assistant.agents.receptionist.booking import (
    Visit,
    list_visits,
)
from backend.assistant.agents.receptionist.changing import create_visit_tools
from backend.assistant.agents.receptionist.prices import check_prices
from backend.assistant.agents.receptionist.voice import (
    SaveNote,
    TransferTool,
    create_voice_receptionist,
)
from backend.assistant.harness.definition import PhoneLine, SpokenLine, ToolContext
from backend.assistant.harness.failures import AgentFailedError
from backend.assistant.harness.runners.text import run_agent
from backend.assistant.harness.runners.voice import SaveLine, run_call
from backend.assistant.harness.subagents import write_request
from backend.assistant.subagents.call_summary import (
    CALL_SUMMARY,
    CallSummary,
    EndedCall,
)
from backend.business_setup.contract import Character, Rulebook

__all__ = [
    "CallSummary",
    "ConversationMessage",
    "EndedCall",
    "OwnerNote",
    "PhoneCall",
    "PhoneLine",
    "Reply",
    "SpokenLine",
    "Turn",
    "Visit",
    "ask_receptionist",
    "list_visits",
    "talk_to_caller",
    "write_call_summary",
]


async def ask_receptionist(
    session_factory: async_sessionmaker[AsyncSession],
    model: Any,
    turn: Turn,
    work_id: str,
    conversation_id: UUID,
    phone_number: str | None = None,
) -> Reply | None:

    receptionist = replace(
        RECEPTIONIST,
        check=partial(check_prices, turn.rules),
        tools=create_visit_tools(conversation_id, phone_number),
    )
    context = ToolContext(RECEPTIONIST.name, session_factory, work_id=work_id)
    try:
        return await run_agent(receptionist, model, context, write_request(turn))
    except AgentFailedError:
        return None


async def write_call_summary(
    session_factory: async_sessionmaker[AsyncSession],
    model: Any,
    call: EndedCall,
    work_id: str,
) -> CallSummary | None:
    """None means that the agent failed. A person already sees that as an exception."""
    context = ToolContext(CALL_SUMMARY.name, session_factory, work_id=work_id)
    try:
        return await run_agent(CALL_SUMMARY, model, context, write_request(call))
    except AgentFailedError:
        return None


@dataclass(frozen=True)
class PhoneCall:
    """What the receptionist needs for one call, and who writes things down."""

    line: PhoneLine
    rules: Rulebook
    local_time: str | None
    character: Character
    save_line: SaveLine
    save_note: SaveNote
    conversation_id: UUID
    phone_number: str | None = None  # the one that they call from
    # The visits that were booked earlier in this conversation.
    visits: Sequence[Visit] = ()
    # Only if this call may be transferred: the ID of its conversation.
    transfer_id: UUID | None = None
    # Only if the caller comes back after a transfer that nobody took.
    said_before: Sequence[SpokenLine] = ()


async def talk_to_caller(
    session_factory: async_sessionmaker[AsyncSession],
    model: Any,
    call: PhoneCall,
    work_id: str,
) -> bool:
    """Talk until the caller hangs up. False means that the agent had to stop."""
    receptionist = create_voice_receptionist(
        call.rules,
        call.local_time,
        call.character,
        call.save_note,
        TransferTool(call.transfer_id) if call.transfer_id else None,
        call.said_before,
        call.conversation_id,
        call.phone_number,
        call.visits,
    )
    context = ToolContext(receptionist.name, session_factory, work_id=work_id)
    try:
        await run_call(receptionist, model, context, call.line, call.save_line)
    except AgentFailedError:
        return False
    return True
