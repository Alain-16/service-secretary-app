from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend.channels.calls import list_calls
from backend.channels.conversations import (
    answer_customer,
    list_messages,
    start_conversation,
)
from backend.channels.messaging.threads import list_threads
from backend.channels.models import (
    Conversation,
    Message,
    OwnerMessage,
    Sender,
    TextThread,
)
from backend.channels.owner_messages import list_open_messages, mark_done
from backend.control.contract import find_costs
from backend.platform.database import DatabaseSession
from backend.platform.errors import NotAllowedError
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.models import Role

ALLOWED_ROLES = {Role.OWNER, Role.ADMINISTRATOR}


async def check_may_read_messages(user: CurrentUser) -> None:
    if user.role not in ALLOWED_ROLES:
        raise NotAllowedError("Only owners and administrators can do this.")


router = APIRouter(
    tags=["conversations"], dependencies=[Depends(check_may_read_messages)]
)


async def find_conversation(conversation_id: UUID, session: DatabaseSession) -> UUID:

    if await session.get(Conversation, conversation_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown conversation")
    await session.commit()
    return conversation_id


async def get_text_model(request: Request) -> Any:
    if request.app.state.text_model is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Set OPENAI_API_KEY in .env first"
        )
    return request.app.state.text_model


ConversationId = Annotated[UUID, Depends(find_conversation)]


class ConversationStarted(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID


class CustomerText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class Answer(BaseModel):
    reply: str | None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sender: Sender
    text: str
    rules_version: int | None
    created_at: datetime


class CallResponse(BaseModel):
    conversation_id: UUID
    caller_number: str | None
    started_at: datetime
    ended_at: datetime | None
    summary: str | None
    # What OpenAI costs for the call and its summary. Twilio sends its own bill.
    dollars: Decimal


class TextThreadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation_id: UUID
    customer_number: str
    started_at: datetime


class OwnerMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    name: str | None
    contact: str | None
    text: str
    is_urgent: bool
    created_at: datetime


@router.post(
    "/conversations",
    response_model=ConversationStarted,
    status_code=status.HTTP_201_CREATED,
)
async def start(session: DatabaseSession) -> Conversation:
    return await start_conversation(session)


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    message: CustomerText,
    conversation_id: ConversationId,
    model: Annotated[Any, Depends(get_text_model)],
    request: Request,
) -> Answer:
    reply = await answer_customer(
        request.app.state.session_factory, model, conversation_id, message.text
    )
    return Answer(reply=reply)


@router.get(
    "/conversations/{conversation_id}/messages", response_model=list[MessageResponse]
)
async def show_messages(
    conversation_id: ConversationId, session: DatabaseSession
) -> list[Message]:
    return await list_messages(session, conversation_id)


@router.get("/calls")
async def show_calls(session: DatabaseSession) -> list[CallResponse]:
    """Read what was said with the address above, and the conversation_id."""
    calls = await list_calls(session)
    costs = await find_costs(session, [call.conversation_id for call in calls])
    return [
        CallResponse(
            conversation_id=call.conversation_id,
            caller_number=call.caller_number,
            started_at=call.started_at,
            ended_at=call.ended_at,
            summary=call.summary,
            dollars=costs.get(call.conversation_id, Decimal(0)),
        )
        for call in calls
    ]


@router.get("/texts", response_model=list[TextThreadResponse])
async def show_texts(session: DatabaseSession) -> Sequence[TextThread]:
    """The customers that we text with. Read the texts with the conversation_id."""
    return await list_threads(session)


@router.get("/owner-messages", response_model=list[OwnerMessageResponse])
async def show_owner_messages(session: DatabaseSession) -> list[OwnerMessage]:
    return await list_open_messages(session)


@router.post(
    "/owner-messages/{message_id}/done", status_code=status.HTTP_204_NO_CONTENT
)
async def finish_owner_message(
    message_id: UUID, user: CurrentUser, session: DatabaseSession
) -> None:
    await mark_done(session, user, message_id)
