"""
REFERENCE FILE - for reading only. The application never imports this file.

STEP 3, UNIT 1: The gateway and the history
    BLOCK 1: What a request is, and where we record it
    BLOCK 2: The gateway itself
    BLOCK 3: Reading the history

Finish and check one block before you start the next. Every file is shown
complete. Search for "BLOCK 2 -" to jump ahead.

THE PROBLEM
    Soon, AI agents will book visits and prepare invoices. A model can
    misunderstand a customer, be tricked by a message, or repeat itself. So it
    must never do anything directly.

THE SOLUTION: ONE DOOR
    An agent can only ASK. The gateway decides, with normal code and no AI.

    agent or staff --> submit_action()
                            |
                       1. Record the request ....... used before? --> first result
                            |
                       2. Check it ................. a check says no --> rejected
                            |
                       3. Who decides? ............. a person --> needs_approval
                            |
                       4. Do it, and record the result
                            |
              +-------------+----------------+
              v             v                v
          confirmed       failed       outcome_unknown
         (certainly)  (certainly not)  (a person must look)

THE MOST IMPORTANT IDEA
    "Failed" and "unknown" are different. If a calendar refuses a visit, we may
    try again. If it does not answer, it may have saved the visit already, and
    trying again could book Maria twice. So we never repeat an unknown outcome.

GOOD TO KNOW
    No real action exists yet. Booking arrives in step 5, so the tests use a
    pretend one. An action that needs approval simply waits for now. Unit 2 adds
    approving, by the owner or an administrator that the owner chose.
"""


# =============================================================================
# BLOCK 1 - WHAT A REQUEST IS, AND WHERE WE RECORD IT
#
# WHY
#   Every request must leave a trace, also the refused ones. And we must notice
#   when the same request arrives twice.
#
# WHAT
#   1. The request and the result, as typed classes.
#   2. One table, "actions". One row is one request and what happened to it.
#
# INSTALL
#   Nothing new in this whole unit.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 1: src/backend/control/__init__.py
#
# NEW. Leave it empty.
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# FILE 2: src/backend/control/gateway/__init__.py
#
# NEW. Leave it empty.
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# FILE 3: src/backend/control/gateway/requests.py
#
# NEW. The actor is separate from the request on purpose. A model can write a
# request, but only our own code can say who is asking.
# -----------------------------------------------------------------------------

"""What goes into the gateway, and what comes out."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backend.business_setup.contract import AgentName
from backend.platform.identity.models import Role


# The actor is who asks for the action. Our own code builds it, from the login
# or from the agent that is running. A model never fills it in, so a caller who
# says "I am the owner" changes nothing (rule A2).
@dataclass(frozen=True)
class StaffActor:
    user_id: UUID
    role: Role


@dataclass(frozen=True)
class AgentActor:
    agent: AgentName


Actor = StaffActor | AgentActor


class ActionRequest(BaseModel):
    """One exact action that someone wants to do."""

    model_config = ConfigDict(extra="forbid")

    # A new random text for each new wish. A retry sends the SAME key again, and
    # that is how the gateway knows it is not a second wish.
    key: str = Field(min_length=1, max_length=200)

    # Plain text, not the Action list, because a model may invent a name. We
    # want to refuse that and see it in the history.
    action: str = Field(min_length=1, max_length=100)
    target_id: UUID | None = None  # the record it is about, such as a visit
    # Which version of that record the actor saw, to notice later changes.
    expected_version: int | None = None
    # The details. JsonValue allows only what can be stored as JSON.
    input: dict[str, JsonValue] = {}


class ActionStatus(StrEnum):
    RECEIVED = "received"  # saved, but nothing was done yet
    NEEDS_APPROVAL = "needs_approval"  # waits for a person
    RUNNING = "running"  # being done at this moment
    CONFIRMED = "confirmed"  # done, for certain
    REJECTED = "rejected"  # a check said no
    FAILED = "failed"  # not done, for certain
    OUTCOME_UNKNOWN = "outcome_unknown"  # perhaps done, a person must look


class ActionResult(BaseModel):
    """Only "confirmed" means that it happened (rule G4)."""

    action_id: UUID
    status: ActionStatus
    reason: str | None = None
    result_ref: str | None = None  # what was made, such as the ID of a visit
    replayed: bool = False  # True when this key was already used before


# -----------------------------------------------------------------------------
# FILE 4: src/backend/control/models.py
#
# NEW. The other areas save IDs such as grant_id without a foreign key. A foreign
# key to a table of another area would tie the two areas together.
# -----------------------------------------------------------------------------

"""Database table for every action that anyone asked for."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.control.gateway.requests import ActionStatus
from backend.platform.database import Base


class ActionRecord(Base):
    """One request and its result. Together, these rows are the history."""

    __tablename__ = "actions"
    __table_args__ = (
        # Exactly one of the two must be filled in: a person or an agent.
        CheckConstraint("(staff_id IS NULL) <> (agent IS NULL)", name="one_actor"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # unique=True is what really stops a double booking after a retry:
    # PostgreSQL refuses a second row with the same key.
    key: Mapped[str] = mapped_column(unique=True)

    # Who asked.
    staff_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    agent: Mapped[str | None]

    # What they asked for.
    action: Mapped[str]
    target_id: Mapped[UUID | None]
    expected_version: Mapped[int | None]
    input: Mapped[dict[str, Any]] = mapped_column(JSONB)

    # What the gateway decided, and why.
    status: Mapped[ActionStatus] = mapped_column(
        Enum(
            ActionStatus,
            native_enum=False,
            length=30,
            values_callable=lambda statuses: [status.value for status in statuses],
        ),
        default=ActionStatus.RECEIVED,
    )
    reason: Mapped[str | None]
    result_ref: Mapped[str | None]
    # Which rules and which permission counted at that moment (rule G5).
    rules_version: Mapped[int | None]
    grant_id: Mapped[UUID | None]

    # The same ID as in the logs, to find everything one request caused.
    correlation_id: Mapped[UUID]
    # The index makes it fast to show the newest actions first.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# -----------------------------------------------------------------------------
# FILE 5: migrations/env.py
#
# CHANGE. One new line: the import of control_models.
# -----------------------------------------------------------------------------

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

# The "models" imports look unused, but they are needed: a table joins
# Base.metadata only when its file is imported. Add every new models.py here.
from backend.business_setup import models as business_setup_models  # noqa: F401
from backend.control import models as control_models  # noqa: F401
from backend.platform.database import Base
from backend.platform.events import models as event_models  # noqa: F401
from backend.platform.identity import models as identity_models  # noqa: F401
from backend.platform.settings import Settings

# Show Alembic's messages in the terminal, as described in alembic.ini.
fileConfig(context.config.config_file_name)

# A normal engine, not an async one. A migration is one command that runs and
# ends, so there is no other work to do while it waits.
engine = create_engine(Settings().database_url.get_secret_value())

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    # A transaction means all or nothing: if a migration fails halfway,
    # PostgreSQL undoes the part that was already done.
    with context.begin_transaction():
        context.run_migrations()


# =============================================================================
# STEP 6 - Save all files, then create the migration, inside backend/:
#
#     uv run alembic revision --autogenerate -m "add actions"
#
# Open the new file in migrations/versions/. It should create the table "actions"
# with a unique "key", a check "one_actor" and an index on "created_at". Then:
#
#     uv run alembic upgrade head
#
# CHECK BLOCK 1
#
#     uv run alembic check        Expected: "No new upgrade operations detected."
#     uv run pytest               Expected: 118 passed, as before
# =============================================================================


# =============================================================================
# BLOCK 2 - THE GATEWAY ITSELF
#
# WHY
#   If each module made its own checks, one of them would forget one. With one
#   door, every action gets the same checks, in the same order.
#
# WHAT
#   1. definitions.py: how one action is described, and the list of all actions.
#   2. checks.py:      may this happen? It only reads and answers.
#   3. submit.py:      the door. It records, checks, runs and records again.
#   4. contract.py:    what other areas may use.
#
# WHY WE SAVE THREE TIMES
#   The gateway saves "received", then "running", then the result. If the power
#   fails, the last saved word tells us how far we came:
#       received  nothing was done, so trying again is safe
#       running   perhaps it was done, so a person must look
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 7: src/backend/control/gateway/definitions.py
#
# NEW. "check" and "run" are functions that each module will deliver. The gateway
# calls them, but does not know what a visit or an invoice is.
# -----------------------------------------------------------------------------

"""How an action is described to the gateway, and the list of all actions."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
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


# Every action that the system can do is listed here. An action that is not in
# this list cannot happen. It is empty until step 5, when booking arrives.
REGISTERED_ACTIONS: dict[Action, ActionDefinition] = {}


# -----------------------------------------------------------------------------
# FILE 8: src/backend/control/gateway/checks.py
#
# NEW. Read check_action from top to bottom: it is the list of checks from
# section 8 of the architecture document.
# -----------------------------------------------------------------------------

"""The checks that every action must pass before it runs. No AI in here."""

from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import (
    CRITICAL_ACTIONS,
    PermissionLevel,
    find_permission,
    get_live_rules,
)
from backend.control.gateway.definitions import (
    REGISTERED_ACTIONS,
    ActionContext,
    ActionDefinition,
)
from backend.control.gateway.requests import (
    ActionRequest,
    ActionStatus,
    Actor,
    AgentActor,
)
from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role


@dataclass(frozen=True)
class Decision:
    """RUNNING means: every check said yes, so go ahead."""

    status: ActionStatus
    reason: str | None = None
    context: ActionContext | None = None
    grant_id: UUID | None = None


async def check_action(
    session: AsyncSession, action_id: UUID, actor: Actor, request: ActionRequest
) -> Decision:
    """Go through the checks in order, and stop at the first no."""
    # Does this action exist? A model may have invented it.
    definition = REGISTERED_ACTIONS.get(request.action)
    if definition is None:
        return reject("This action does not exist.")

    # May this person or agent ask for it at all?
    if not may_ask(actor, definition):
        return reject("You may not ask for this action.")

    # Are the details complete and correct?
    try:
        details = definition.input_type.model_validate(request.input)
    except ValidationError as error:
        return reject(describe_problems(error))

    # Agents work by the owner's rules. Without rules, they do nothing.
    rules = await get_live_rules(session)
    if rules is None and isinstance(actor, AgentActor):
        return reject("The owner has not published any business rules yet.")

    # Does it fit the current situation? Only the module that owns the record
    # knows, so we ask that module (rule G2).
    context = ActionContext(
        session=session,
        action_id=action_id,
        actor=actor,
        target_id=request.target_id,
        expected_version=request.expected_version,
        input=details,
        rules=rules,
    )
    try:
        await definition.check(context)
    except ConflictError as error:
        return reject(str(error), context)

    return await check_who_decides(session, actor, request, context)


async def check_who_decides(
    session: AsyncSession, actor: Actor, request: ActionRequest, context: ActionContext
) -> Decision:
    """The last check: go ahead now, or wait for a person?"""
    if isinstance(actor, AgentActor):
        permission = await find_permission(session, request.action, actor.agent)
        if permission.level is PermissionLevel.GRANTED:
            return Decision(
                ActionStatus.RUNNING, context=context, grant_id=permission.grant_id
            )
    # Staff do their own work without asking, except for critical actions. When
    # the owner clicks, that click is the approval.
    elif actor.role is Role.OWNER or request.action not in CRITICAL_ACTIONS:
        return Decision(ActionStatus.RUNNING, context=context)

    return Decision(
        ActionStatus.NEEDS_APPROVAL,
        reason="This waits for approval. It has not been done.",
        context=context,
    )


def may_ask(actor: Actor, definition: ActionDefinition) -> bool:
    if isinstance(actor, AgentActor):
        return actor.agent in definition.agents
    return actor.role in definition.roles


def reject(reason: str, context: ActionContext | None = None) -> Decision:
    return Decision(ActionStatus.REJECTED, reason=reason, context=context)


def describe_problems(error: ValidationError) -> str:
    """Say which details are wrong or missing, so an agent can ask for them."""
    problems = []
    for problem in error.errors():
        where = ".".join(str(part) for part in problem["loc"]) or "input"
        problems.append(f"{where}: {problem['msg']}")
    return "; ".join(problems)


# -----------------------------------------------------------------------------
# FILE 9: src/backend/control/gateway/submit.py
#
# NEW. Start reading at submit_action. The other functions are its steps.
# -----------------------------------------------------------------------------

"""The one door that every action goes through."""

import asyncio
import logging
from dataclasses import replace
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.control.gateway.checks import Decision, check_action
from backend.control.gateway.definitions import REGISTERED_ACTIONS, ActionContext
from backend.control.gateway.requests import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    Actor,
    StaffActor,
)
from backend.control.models import ActionRecord
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.logs import current_correlation_id

logger = logging.getLogger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]

# In these two, something may still happen. The others are final for now.
UNFINISHED = {ActionStatus.RECEIVED, ActionStatus.RUNNING}


async def submit_action(
    session_factory: SessionFactory, actor: Actor, request: ActionRequest
) -> ActionResult:
    """Check one action, do it if everything says yes, and record the result.

    The gateway opens its own sessions, because it must save each step at once.
    If the power fails, the last saved step tells us how far we came:
    "received" means nothing was done, "running" means we do not know.
    """
    action_id = await record_request(session_factory, actor, request)
    if action_id is None:
        return await find_first_result(session_factory, actor, request)

    try:
        async with session_factory() as session:
            decision = await check_action(session, action_id, actor, request)
    except Exception:
        logger.exception("Checking action %s failed", action_id)
        decision = Decision(
            ActionStatus.FAILED, "The checks could not be completed. Nothing was done."
        )

    async with session_factory() as session:
        await save_decision(session, action_id, decision)
        await session.commit()

    if decision.status is not ActionStatus.RUNNING:
        return ActionResult(
            action_id=action_id, status=decision.status, reason=decision.reason
        )
    return await run_action(session_factory, request, decision.context)


async def record_request(
    session_factory: SessionFactory, actor: Actor, request: ActionRequest
) -> UUID | None:
    """Save the request first. Return None if this key was used before."""
    new_row = (
        insert(ActionRecord)
        .values(
            id=uuid4(),
            **describe_request(actor, request),
            status=ActionStatus.RECEIVED,
            correlation_id=current_correlation_id(),
        )
        # If two retries arrive at the same moment, PostgreSQL lets one win. The
        # other one gets no row back, instead of an error.
        .on_conflict_do_nothing(index_elements=[ActionRecord.key])
        .returning(ActionRecord.id)
    )
    async with session_factory() as session:
        action_id = await session.scalar(new_row)
        await session.commit()
    return action_id


async def find_first_result(
    session_factory: SessionFactory, actor: Actor, request: ActionRequest
) -> ActionResult:
    """Answer a retry with what happened the first time. Nothing runs again."""
    async with session_factory() as session:
        record = (
            await session.scalars(
                select(ActionRecord).where(ActionRecord.key == request.key)
            )
        ).one()

    # The same key must mean the same wish by the same actor. Otherwise someone
    # could be told "confirmed" about something that was never done.
    for name, value in describe_request(actor, request).items():
        if getattr(record, name) != value:
            raise ConflictError("This key was already used for another request.")

    reason = record.reason
    if record.status in UNFINISHED:
        reason = "This is still being done. Do not say that it is finished."
    return ActionResult(
        action_id=record.id,
        status=record.status,
        reason=reason,
        result_ref=record.result_ref,
        replayed=True,
    )


def describe_request(actor: Actor, request: ActionRequest) -> dict[str, object]:
    """The columns that say who asked for what."""
    is_staff = isinstance(actor, StaffActor)
    return {
        **request.model_dump(),
        "staff_id": actor.user_id if is_staff else None,
        "agent": None if is_staff else actor.agent.value,
    }


async def run_action(
    session_factory: SessionFactory, request: ActionRequest, context: ActionContext
) -> ActionResult:
    """Do the work. The change and its result are saved in one commit."""
    definition = REGISTERED_ACTIONS[request.action]
    action_id = context.action_id
    try:
        async with (
            asyncio.timeout(definition.timeout_seconds),
            session_factory() as session,
        ):
            result_ref = await definition.run(replace(context, session=session))
            result = ActionResult(
                action_id=action_id,
                status=ActionStatus.CONFIRMED,
                result_ref=result_ref,
            )
            await save_result(session, result)
            await session.commit()
            return result
    except (ConflictError, NotAllowedError) as error:
        # The module refused, so we know that nothing was done.
        result = ActionResult(
            action_id=action_id, status=ActionStatus.FAILED, reason=str(error)
        )
    except Exception:
        # For example, a calendar did not answer in time. It may have saved the
        # visit, so trying again could book it twice.
        logger.exception("The outcome of action %s is unknown", action_id)
        result = ActionResult(
            action_id=action_id,
            status=ActionStatus.OUTCOME_UNKNOWN,
            reason="We do not know if this was done. A person must check first.",
        )

    async with session_factory() as session:
        await save_result(session, result)
        await session.commit()
    return result


async def save_decision(
    session: AsyncSession, action_id: UUID, decision: Decision
) -> None:
    rules = decision.context.rules if decision.context else None
    is_finished = decision.status in (ActionStatus.REJECTED, ActionStatus.FAILED)
    await session.execute(
        update(ActionRecord)
        .where(ActionRecord.id == action_id)
        .values(
            status=decision.status,
            reason=decision.reason,
            rules_version=rules.version if rules else None,
            grant_id=decision.grant_id,
            finished_at=func.now() if is_finished else None,
        )
    )


async def save_result(session: AsyncSession, result: ActionResult) -> None:
    await session.execute(
        update(ActionRecord)
        .where(ActionRecord.id == result.action_id)
        .values(
            status=result.status,
            reason=result.reason,
            result_ref=result.result_ref,
            finished_at=func.now(),
        )
    )


# -----------------------------------------------------------------------------
# FILE 10: src/backend/control/contract.py
#
# NEW. It only passes names on, so other areas never import the gateway's own
# files. The test of the import rules checks this.
# -----------------------------------------------------------------------------

"""PUBLIC: how the rest of the app asks for an action."""

from backend.control.gateway.requests import (
    ActionRequest,
    ActionResult,
    ActionStatus,
    Actor,
    AgentActor,
    StaffActor,
)
from backend.control.gateway.submit import submit_action

__all__ = [
    "ActionRequest",
    "ActionResult",
    "ActionStatus",
    "Actor",
    "AgentActor",
    "StaffActor",
    "submit_action",
]


# -----------------------------------------------------------------------------
# FILE 11: tests/test_gateway.py
#
# NEW. Each test is one promise of the gateway. If you change the gateway later,
# these tests tell you which promise you broke.
# -----------------------------------------------------------------------------

"""The gateway, tried with one pretend action: booking a visit."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import Login
from pydantic import BaseModel
from sqlalchemy import func, select
from test_rulebook import SAMPLE

from backend.business_setup.contract import Action, AgentName, Rulebook
from backend.business_setup.permissions import grant, list_permissions, revoke
from backend.business_setup.versions import publish, save_draft
from backend.control.contract import (
    ActionRequest,
    ActionResult,
    Actor,
    AgentActor,
    StaffActor,
    submit_action,
)
from backend.control.gateway.definitions import (
    REGISTERED_ACTIONS,
    ActionContext,
    ActionDefinition,
)
from backend.control.models import ActionRecord
from backend.platform.errors import ConflictError
from backend.platform.events.models import OutboxEvent
from backend.platform.events.publishing import EventPayload, publish_event
from backend.platform.identity.models import Role, User
from backend.platform.identity.users import find_user_by_email

pytestmark = pytest.mark.anyio

RECEPTIONIST = AgentActor(AgentName.RECEPTIONIST)


class VisitDetails(BaseModel):
    day: str
    minutes: int


class VisitBooked(EventPayload):
    event_type = "VisitBooked"


async def check_visit(context: ActionContext) -> None:
    if context.input.day == "sunday":
        raise ConflictError("We are closed on Sunday.")


async def book_visit(context: ActionContext) -> str:
    """Pretend to book. The saved event proves that it happened."""
    visit_id = uuid4()
    publish_event(
        context.session,
        VisitBooked(),
        source="test",
        subject_id=visit_id,
        source_version=1,
    )
    await context.session.flush()
    return str(visit_id)


BOOK = ActionDefinition(
    input_type=VisitDetails,
    agents=frozenset({AgentName.RECEPTIONIST}),
    roles=frozenset({Role.OWNER, Role.DISPATCHER}),
    check=check_visit,
    run=book_visit,
)


@pytest.fixture(autouse=True)
def register(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Register the pretend actions for one test. A test may change them."""

    def change(**changes: Any) -> None:
        definition = replace(BOOK, **changes)
        for action in (Action.RESERVE_APPOINTMENT, Action.ISSUE_REFUND):
            monkeypatch.setitem(REGISTERED_ACTIONS, action, definition)

    change()
    return change


@pytest.fixture
async def owner(login: Login, session_factory) -> User:
    """An owner who published the rules and lets the receptionist book."""
    await login("ana@example.com")
    async with session_factory() as session:
        user = await find_user_by_email(session, "ana@example.com")
        rules = Rulebook.model_validate(SAMPLE)
        draft = await save_draft(session, user, rules, [], [], None)
        await publish(session, user, draft)
        await grant(session, user, Action.RESERVE_APPOINTMENT, AgentName.RECEPTIONIST)
    return user


Submit = Callable[..., Awaitable[ActionResult]]


@pytest.fixture
def submit(session_factory) -> Submit:
    async def send(actor: Actor = RECEPTIONIST, **changes: Any) -> ActionResult:
        details = {
            "key": str(uuid4()),
            "action": "reserve_appointment",
            "input": {"day": "monday", "minutes": 60},
        }
        request = ActionRequest.model_validate(details | changes)
        return await submit_action(session_factory, actor, request)

    return send


@pytest.fixture
def count_visits(session_factory) -> Callable[[], Awaitable[int]]:
    async def count() -> int:
        async with session_factory() as session:
            return await session.scalar(select(func.count()).select_from(OutboxEvent))

    return count


async def read_record(session_factory, action_id: UUID) -> ActionRecord:
    async with session_factory() as session:
        return await session.get_one(ActionRecord, action_id)


# --- Yes, no, or wait ---------------------------------------------------------


async def test_a_granted_action_runs_and_is_recorded(
    owner: User, submit: Submit, count_visits, session_factory
) -> None:
    result = await submit()
    assert result.status == "confirmed"
    assert await count_visits() == 1

    record = await read_record(session_factory, result.action_id)
    assert (record.agent, record.staff_id) == ("receptionist", None)
    assert record.result_ref == result.result_ref
    assert record.rules_version is not None
    assert record.grant_id is not None
    assert record.finished_at is not None


async def test_a_permission_that_was_taken_back_counts_at_once(
    owner: User, submit: Submit, count_visits, session_factory
) -> None:
    async with session_factory() as session:
        [permission] = await list_permissions(session)
        await revoke(session, owner, permission)
    assert (await submit()).status == "needs_approval"
    assert await count_visits() == 0


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"action": "book_everything"}, "does not exist"),
        ({"action": "send_reminder"}, "does not exist"),  # not registered
        ({"actor": AgentActor(AgentName.CALL_SUMMARY)}, "may not ask"),
        ({"input": {"day": "monday"}}, "minutes: Field required"),
        ({"input": {"day": "sunday", "minutes": 60}}, "closed on Sunday"),
    ],
)
async def test_a_failed_check_stops_the_action(
    owner: User, submit: Submit, count_visits, changes: dict[str, Any], reason: str
) -> None:
    result = await submit(**changes)
    assert result.status == "rejected"
    assert reason in result.reason
    assert await count_visits() == 0


async def test_critical_actions_wait_for_everyone_but_the_owner(
    owner: User, submit: Submit, count_visits
) -> None:
    dispatcher = StaffActor(owner.id, Role.DISPATCHER)
    assert (await submit(action="issue_refund")).status == "needs_approval"
    assert (await submit(dispatcher, action="issue_refund")).status == "needs_approval"
    assert await count_visits() == 0

    assert (await submit(dispatcher)).status == "confirmed"
    boss = StaffActor(owner.id, Role.OWNER)
    assert (await submit(boss, action="issue_refund")).status == "confirmed"
    technician = StaffActor(owner.id, Role.TECHNICIAN)
    assert (await submit(technician)).status == "rejected"


async def test_agents_do_nothing_without_published_rules(
    login: Login, submit: Submit
) -> None:
    result = await submit()
    assert result.status == "rejected"
    assert "business rules" in result.reason


# --- Doing it only once -------------------------------------------------------


async def test_a_retry_gets_the_first_result(
    owner: User, submit: Submit, count_visits
) -> None:
    first = await submit(key="maria-1")
    again = await submit(key="maria-1")
    assert again == first.model_copy(update={"replayed": True})
    assert await count_visits() == 1


async def test_five_retries_at_the_same_moment_book_once(
    owner: User, submit: Submit, count_visits
) -> None:
    results = await asyncio.gather(*(submit(key="maria-1") for _ in range(5)))
    assert sorted(result.replayed for result in results) == [False] + [True] * 4
    assert await count_visits() == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"input": {"day": "tuesday", "minutes": 60}},
        {"action": "issue_refund"},
        {"target_id": str(uuid4())},
        {"expected_version": 2},
        {"actor": AgentActor(AgentName.OPERATIONS_TOOL)},
    ],
)
async def test_a_key_cannot_be_used_for_something_else(
    owner: User, submit: Submit, changes: dict[str, Any]
) -> None:
    await submit(key="maria-1")
    with pytest.raises(ConflictError):
        await submit(key="maria-1", **changes)


# --- When something goes wrong ------------------------------------------------


async def test_a_refusal_while_running_undoes_everything(
    owner: User, submit: Submit, count_visits, register
) -> None:
    async def lose_the_slot(context: ActionContext) -> str:
        await book_visit(context)
        raise ConflictError("Someone else just took this time.")

    register(run=lose_the_slot)
    result = await submit()
    assert (result.status, result.reason) == (
        "failed",
        "Someone else just took this time.",
    )
    assert await count_visits() == 0


async def test_no_answer_means_unknown_and_is_never_repeated(
    owner: User, submit: Submit, register, session_factory
) -> None:
    calls = []

    async def wait_forever(context: ActionContext) -> str:
        calls.append(context.action_id)
        await asyncio.sleep(3)
        return "never"

    register(run=wait_forever, timeout_seconds=0.1)
    first = await submit(key="maria-1")
    assert first.status == "outcome_unknown"
    assert (await submit(key="maria-1")).status == "outcome_unknown"
    assert len(calls) == 1
    record = await read_record(session_factory, first.action_id)
    assert record.status == "outcome_unknown"


async def test_an_error_in_a_check_means_nothing_was_done(
    owner: User, submit: Submit, count_visits, register
) -> None:
    async def crash(context: ActionContext) -> None:
        raise RuntimeError("The calendar is broken")

    register(check=crash)
    result = await submit()
    assert result.status == "failed"
    assert "calendar" not in result.reason  # details belong in the logs
    assert await count_visits() == 0


async def test_a_power_failure_leaves_the_action_running(
    owner: User, submit: Submit, register, session_factory
) -> None:
    started = asyncio.Event()

    async def start_and_wait(context: ActionContext) -> str:
        started.set()
        await asyncio.sleep(60)
        return "never"

    register(run=start_and_wait)
    working = asyncio.create_task(submit(key="maria-1"))
    await started.wait()
    working.cancel()  # stops the gateway in the middle of its work
    with pytest.raises(asyncio.CancelledError):
        await working

    retry = await submit(key="maria-1")
    assert (retry.status, retry.replayed) == ("running", True)
    assert "still being done" in retry.reason


# =============================================================================
# CHECK BLOCK 2
#
#     uv run pytest tests/test_gateway.py      Expected: 20 passed
#     uv run ruff check                        Expected: "All checks passed!"
#
# TRY IT: BREAK IT ON PURPOSE
#   In checks.py, replace
#
#       if permission.level is PermissionLevel.GRANTED:
#
#   with "if True:" and run the tests again. A test about a permission that was
#   taken back must fail. Then undo it.
# =============================================================================


# =============================================================================
# BLOCK 3 - READING THE HISTORY
#
# WHY
#   The owner must be able to see what the agents did, and why something was
#   refused.
#
# WHAT
#   One address, GET /actions, for owners and administrators.
# =============================================================================


# -----------------------------------------------------------------------------
# FILE 12: src/backend/control/history_router.py
#
# NEW. It only reads. There is no address here to do an action.
# -----------------------------------------------------------------------------

"""API address for the history: who asked for what, and what happened."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from backend.control.gateway.requests import ActionStatus
from backend.control.models import ActionRecord
from backend.platform.database import DatabaseSession
from backend.platform.errors import NotAllowedError
from backend.platform.identity.login_cookie import CurrentUser
from backend.platform.identity.models import Role

HISTORY_ROLES = {Role.OWNER, Role.ADMINISTRATOR}


async def check_may_read_history(user: CurrentUser) -> None:
    if user.role not in HISTORY_ROLES:
        raise NotAllowedError("Only owners and administrators can see the history.")


# There is no address to send any action you like. Staff use the address of each
# module, such as "book a visit", and that address asks the gateway.
router = APIRouter(
    prefix="/actions",
    tags=["actions"],
    dependencies=[Depends(check_may_read_history)],
)


class ActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    staff_id: UUID | None
    agent: str | None
    action: str
    target_id: UUID | None
    input: dict[str, Any]
    status: ActionStatus
    reason: str | None
    result_ref: str | None
    rules_version: int | None
    grant_id: UUID | None
    correlation_id: UUID
    created_at: datetime
    finished_at: datetime | None


@router.get("", response_model=list[ActionResponse])
async def show_history(
    session: DatabaseSession,
    status: ActionStatus | None = None,
    # To see older ones, send the created_at of the last action you received.
    before: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ActionRecord]:
    """Show the newest actions first."""
    query = select(ActionRecord).order_by(ActionRecord.created_at.desc()).limit(limit)
    if status is not None:
        query = query.where(ActionRecord.status == status)
    if before is not None:
        query = query.where(ActionRecord.created_at < before)
    return list(await session.scalars(query))


# -----------------------------------------------------------------------------
# FILE 13: src/backend/entrypoints/api.py
#
# CHANGE. Two new lines: the import of history_router, and
# app.include_router(history_router).
# -----------------------------------------------------------------------------

"""Starts the API process and connects its parts."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from backend.business_setup.permissions_router import router as permissions_router
from backend.business_setup.router import router as rulebook_router
from backend.control.history_router import router as history_router
from backend.entrypoints.request_log import RequestLog
from backend.platform.database import (
    create_database_engine,
    create_session_factory,
    is_database_reachable,
)
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.google import create_google_client
from backend.platform.identity.google import router as google_router
from backend.platform.identity.router import router as login_router
from backend.platform.identity.staff_router import router as staff_router
from backend.platform.logs import configure_logging
from backend.platform.settings import Settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = Settings()
    app.state.engine = create_database_engine(settings.database_url.get_secret_value())
    app.state.session_factory = create_session_factory(app.state.engine)
    app.state.settings = settings
    app.state.google = create_google_client(settings)

    yield

    await app.state.engine.dispose()


app = FastAPI(title="Service Secretary API", lifespan=lifespan)

# Adds the addresses from router.py to the application.
app.include_router(login_router)
app.include_router(google_router)
app.include_router(staff_router)
app.include_router(rulebook_router)
app.include_router(permissions_router)
app.include_router(history_router)

# Remembers, for 10 minutes, which Google login someone started.
app.add_middleware(
    SessionMiddleware,
    secret_key=secrets.token_urlsafe(32),
    session_cookie="google_login",
    max_age=600,
    path="/auth/google",
    https_only=True,
)
# Added last, so it is the outermost layer and sees every request.
app.add_middleware(RequestLog)


# When any part of the app raises one of these errors, FastAPI calls the matching
# function to build the answer. So the endpoints do not each have to catch them.
@app.exception_handler(NotAllowedError)
async def answer_not_allowed(request: Request, error: NotAllowedError) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status.HTTP_403_FORBIDDEN)


@app.exception_handler(ConflictError)
async def answer_conflict(request: Request, error: ConflictError) -> JSONResponse:
    return JSONResponse({"detail": str(error)}, status.HTTP_409_CONFLICT)


@app.get("/health")
async def check_health(request: Request, response: Response) -> dict[str, str]:
    """Report whether the app can do its job right now."""
    if await is_database_reachable(request.app.state.engine):
        return {"status": "ok"}

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "unavailable"}


# -----------------------------------------------------------------------------
# FILE 14: tests/test_action_history.py
#
# NEW.
# -----------------------------------------------------------------------------

"""Who can read the history, and what it shows."""

import pytest
from conftest import Login
from httpx2 import AsyncClient

from backend.business_setup.contract import AgentName
from backend.control.contract import ActionRequest, AgentActor, submit_action
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio


async def test_even_an_invented_action_is_in_the_history(
    login: Login, session_factory
) -> None:
    for number in range(3):
        request = ActionRequest(key=str(number), action="hack", input={"n": number})
        await submit_action(
            session_factory, AgentActor(AgentName.RECEPTIONIST), request
        )

    owner = await login("ana@example.com")
    newest = (await owner.get("/actions", params={"limit": 2})).json()
    assert [action["input"]["n"] for action in newest] == [2, 1]
    assert {a["agent"] for a in newest} == {"receptionist"}
    assert {a["status"] for a in newest} == {"rejected"}

    page = {"before": newest[-1]["created_at"]}
    older = (await owner.get("/actions", params=page)).json()
    assert [action["input"]["n"] for action in older] == [0]
    confirmed = await owner.get("/actions", params={"status": "confirmed"})
    assert confirmed.json() == []


async def test_who_may_read_the_history(login: Login, visitor: AsyncClient) -> None:
    operator = await login("bob@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert (await operator.get("/actions")).status_code == 200
    assert (await tom.get("/actions")).status_code == 403
    assert (await visitor.get("/actions")).status_code == 401


# =============================================================================
# CHECK BLOCK 3 - run inside backend/
#
# 1. All tests.                       Expected: 140 passed
#
#        uv run pytest
#
# 2. The style.                       Expected: no mistakes
#
#        uv run ruff check
#        uv run ruff format
#
# 3. Start the API and open http://localhost:8000/docs
#    Expected: a new part "actions". After you log in, GET /actions answers [],
#    because no action exists yet.
#
#        uv run fastapi dev
#
# 4. In README.md, add this row to the table, below business_setup:
#
#    | `src/backend/control/` | The gateway: checks and records every action |
# =============================================================================
