"""How the receptionist finds, moves and cancels a visit of the customer."""

import asyncio
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.assistant.agents.receptionist.booking import (
    NOT_CLEAR,
    SECONDS_TO_WAIT,
    create_booking_tools,
    finish_anyway,
    write_window,
)
from backend.assistant.harness.definition import AgentTool, ToolContext
from backend.business_setup.contract import Action
from backend.control.contract import (
    ActionRequest,
    ActionStatus,
    ChangeRequest,
    find_visits_of,
    list_changes,
    submit_action,
)
from backend.platform.errors import ConflictError

CHANGING = """\
- If the customer asks about a visit that they have, or wants to move or cancel one,
  first use find_visits. It gives only the visits that belong to the phone number that
  they call or write from. Nobody can change a visit from another number.
- If it gives no visit, say that you do not see one for this phone number, and take a
  message with what they want. Never say if somebody else has a visit.
- If can_change is false, it is too late to change it yourself. Say so, and take an
  urgent message for the owner. Mention a fee only if the rules have one for this.
- To move a visit, use find_times for the same service and offer two or three times.
- Before you use move_visit or cancel_visit, say which visit it is, and for a move also
  the new day and window. Ask if it is right, and use the tool only after a clear yes.
- If they only say that a time is bad, ask if they want to move it. Do not cancel it.
- Say that a visit is moved or cancelled only if the tool said so.
- Never book a second visit to move one. After a visit is moved or cancelled, you do
  not need to take a message about it."""

MOVED = "The visit is moved to the new time."
CANCELLED = "The visit is cancelled."
WAITS = (
    "Nothing is changed yet. The owner must approve it first, and already has the"
    " request. The company will let the customer know."
)


class VisitsQuestion(BaseModel):
    """It needs no details, because our code knows the phone number."""

    model_config = ConfigDict(extra="forbid")


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visit_id: UUID = Field(description="From find_visits")


class MoveRequest(CancelRequest):
    start: AwareDatetime = Field(description="The start of a time from find_times")


def create_visit_tools(
    conversation_id: UUID | None = None, phone_number: str | None = None
) -> tuple[AgentTool, ...]:
    """Everything about visits. phone_number is the one that they call or write from."""
    changer = VisitChanger(conversation_id, phone_number)
    return (
        *create_booking_tools(conversation_id, phone_number),
        AgentTool(
            name="find_visits",
            description="Look up the visits of this customer, by their phone number.",
            input_type=VisitsQuestion,
            run=changer.find,
        ),
        AgentTool(
            name="move_visit",
            description="Move a visit, after the customer said yes to the new time.",
            input_type=MoveRequest,
            run=changer.move,
            one_at_a_time=True,
        ),
        AgentTool(
            name="cancel_visit",
            description="Cancel a visit, after the customer said yes to that.",
            input_type=CancelRequest,
            run=changer.cancel,
            one_at_a_time=True,
        ),
    )


class VisitChanger:
    """It belongs to one conversation, and to the phone number of that customer."""

    def __init__(self, conversation_id: UUID | None, phone_number: str | None) -> None:
        self.conversation_id = conversation_id
        self.phone_number = phone_number

    async def find(self, context: ToolContext, _question: VisitsQuestion) -> Any:
        async with context.session_factory() as session:
            visits = await find_visits_of(session, self.get_number())
        if not visits:
            return "There is no visit for this phone number."
        return [
            {
                "visit_id": str(booking.id),
                "service_id": booking.service_id,
                "when": write_window(visit.start, visit.end),
                "can_change": visit.can_change,
            }
            for booking, visit in visits
        ]

    async def move(self, context: ToolContext, request: MoveRequest) -> str:
        details = {"start": request.start.isoformat()}
        return await self.change(
            context, Action.RESCHEDULE_APPOINTMENT, request.visit_id, details, MOVED
        )

    async def cancel(self, context: ToolContext, request: CancelRequest) -> str:
        return await self.change(
            context, Action.CANCEL_APPOINTMENT, request.visit_id, {}, CANCELLED
        )

    async def change(
        self,
        context: ToolContext,
        action: Action,
        visit_id: UUID,
        details: dict[str, str],
        done: str,
    ) -> str:
        number = self.get_number()
        earlier = await self.wait_for_others(context, visit_id)
        if any(
            change.action is action and change.status is ActionStatus.CONFIRMED
            for change in earlier
        ):
            return done  # the customer wrote "yes" and then "thanks"
        request = ActionRequest(
            # The number makes a new attempt possible after a refused one.
            key=f"change-{visit_id}-{len(earlier)}",
            action=action,
            target_id=visit_id,
            input={
                "conversation_id": str(self.conversation_id),
                "phone_number": number,
            }
            | details,
        )
        result = await finish_anyway(
            submit_action(context.session_factory, context.actor, request)
        )
        if result.status in (ActionStatus.REJECTED, ActionStatus.FAILED):
            raise ConflictError(result.reason or "Nothing was changed")
        if result.status is ActionStatus.CONFIRMED:
            return done
        return WAITS if result.status is ActionStatus.NEEDS_APPROVAL else NOT_CLEAR

    def get_number(self) -> str:
        if self.phone_number is None:
            raise ConflictError(
                "We do not know which number they call from, so we cannot find or change"
                " their visit. Take a message for the owner"
            )
        return self.phone_number

    async def wait_for_others(
        self, context: ToolContext, visit_id: UUID
    ) -> list[ChangeRequest]:
        """Another change of this visit can be busy at this moment."""
        for _second in range(SECONDS_TO_WAIT):
            async with context.session_factory() as session:
                changes = await list_changes(session, visit_id)
            if not any(change.is_busy for change in changes):
                break
            await asyncio.sleep(1)
        return changes
