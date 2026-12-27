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
