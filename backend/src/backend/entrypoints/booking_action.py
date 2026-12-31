"""Connects booking with the gateway. The API and the voice process both use this."""

from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Action, AgentName
from backend.control.booking import set_find_times
from backend.control.contract import ActionContext, ActionDefinition
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.entrypoints.visit_changes import register_visit_changes
from backend.operations.scheduling.free_times import ArrivalWindow, find_free_windows
from backend.operations.scheduling.ports import (
    CalendarPort,
    CalendarUnavailableError,
)
from backend.operations.scheduling.visits import (
    VisitDetails,
    book_visit,
    check_visit,
    find_booking_deadline,
)
from backend.platform.errors import ConflictError

# Waiting for our turn, and then three questions to Google, of at most 10 seconds each.
TIMEOUT_SECONDS = 50


def register_booking(calendar: CalendarPort) -> None:
    """From now on, this process can book, move and cancel visits."""

    async def check(context: ActionContext) -> None:
        await check_visit(context.session, calendar, context.input)

    async def run(context: ActionContext) -> str:
        # The ID of the action is also the ID of the visit. So one action can never
        # become two visits.
        return await book_visit(
            context.session, calendar, context.action_id, context.input
        )

    async def find_deadline(context: ActionContext) -> datetime:
        return await find_booking_deadline(context.session, context.input)

    async def find_times(
        session: AsyncSession, service_id: str, first_day: date, last_day: date
    ) -> Sequence[ArrivalWindow]:
        try:
            return await find_free_windows(
                session, calendar, service_id, first_day, last_day
            )
        except CalendarUnavailableError as error:
            raise ConflictError(
                "The calendar does not answer now. Take a message for the owner"
            ) from error

    set_find_times(find_times)
    register_visit_changes(calendar)
    REGISTERED_ACTIONS[Action.RESERVE_APPOINTMENT] = ActionDefinition(
        input_type=VisitDetails,
        agents=frozenset({AgentName.RECEPTIONIST}),
        roles=frozenset(),
        check=check,
        run=run,
        timeout_seconds=TIMEOUT_SECONDS,
        find_deadline=find_deadline,
    )
