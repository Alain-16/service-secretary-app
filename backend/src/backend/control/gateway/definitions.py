from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import Action, AgentName, LiveRules
from backend.control.gateway.requests import Actor
from backend.platform.identity.models import Role


@dataclass(frozen=True)
class ActionContext:
    """Everything that the functions of one action receive."""

    session: AsyncSession
    action_id: UUID
    actor: Actor
    target_id: UUID | None
    expected_version: int | None
    input: Any  # already checked: an object of the action's input_type
    rules: LiveRules | None  # None only for staff, before the first rules


@dataclass(frozen=True)
class ActionDefinition:
    """One action that the system can do.

    check looks at the current situation, for example: is this visit still
    planned, may we text this customer, does the calendar answer? It changes
    nothing. It raises a ConflictError with the reason if the answer is no.

    run does the work and returns what it made, such as the ID of a visit.
      - It must NOT commit. The gateway saves the change and the result together.
      - A ConflictError means: nothing was done. So raise it only before anything
        outside our database was changed, such as a client's calendar.
      - Any other error means: we do not know.
    """

    input_type: type[BaseModel]
    # Who may ask for this at all. The owner's permission comes after this.
    agents: frozenset[AgentName]
    roles: frozenset[Role]
    check: Callable[[ActionContext], Awaitable[None]]
    run: Callable[[ActionContext], Awaitable[str | None]]
    timeout_seconds: float = 30
    # When a decision would come too late, such as the start of the visit. It
    # only matters if that is sooner than the normal 24 hours.
    find_deadline: Callable[[ActionContext], Awaitable[datetime]] | None = None


# Every action that the system can do is listed here. An action that is not in
# this list cannot happen. entrypoints/ adds them when a process starts. The voice
# process adds transfer_call, and booking comes in step 5.
REGISTERED_ACTIONS: dict[Action, ActionDefinition] = {}
