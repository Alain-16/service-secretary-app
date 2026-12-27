"""What gets stuck must reach a person, and never disappear."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import Login
from httpx2 import AsyncClient
from sqlalchemy import func, select, update
from test_approvals import REFUND, ana, choose, id_of, make_overdue  # noqa: F401
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    book_visit,
    count_visits,
    owner,
    read_record,
    register,
    submit,
)

from backend.control.contract import ActionStatus
from backend.control.exceptions.finding import find_new_problems
from backend.control.gateway.definitions import ActionContext
from backend.control.models import ActionRecord, ApprovalRequest, ExceptionCase
from backend.platform.identity.models import Role

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

DONE = {"resolution": "resolved", "note": "It is in the calendar"}


async def no_answer(context: ActionContext) -> str:
    raise RuntimeError("The calendar did not answer")


@pytest.fixture
async def unknown(ana: AsyncClient, submit: Submit, register) -> dict[str, Any]:
    """An open exception: a booking with an unknown result."""
    register(run=no_answer)
    await submit(key="maria-1")
    [case] = (await ana.get("/exceptions")).json()
    return case


async def close(browser: AsyncClient, case: dict[str, Any], **details: Any) -> int:
    address = f"/exceptions/{case['id']}/close"
    return (await browser.post(address, json=DONE | details)).status_code


async def change_action(session_factory, action_id: UUID, **values: Any) -> None:
    async with session_factory() as session:
        await session.execute(
            update(ActionRecord).where(ActionRecord.id == action_id).values(**values)
        )
        await session.commit()


def minutes_ago(minutes: int) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


# --- What reaches the list ----------------------------------------------------


async def test_an_unknown_result_reaches_a_person(
    ana: AsyncClient, unknown: dict[str, Any]
) -> None:
    assert (unknown["kind"], unknown["is_urgent"]) == ("outcome_unknown", True)
    assert unknown["action"]["input"] == {"day": "monday", "minutes": 60}
    assert (unknown["responsible_id"], unknown["is_taken"]) == (await id_of(ana), False)


async def test_an_expired_approval_reaches_a_person_once(
    ana: AsyncClient, submit: Submit, session_factory
) -> None:
    waiting = await submit(**REFUND)
    await make_overdue(session_factory, waiting.action_id)
    # Two lists at the same moment both look for expired requests.
    await asyncio.gather(*(ana.get(a) for a in ["/approvals", "/exceptions"] * 3))
    [case] = (await ana.get("/exceptions")).json()
    assert (case["kind"], case["is_urgent"]) == ("approval_expired", False)
    assert case["action"]["status"] == "expired"


async def test_normal_results_are_not_exceptions(
    ana: AsyncClient, submit: Submit
) -> None:
    await submit()
    await submit(action="invented")
    await submit(**REFUND)
    assert (await ana.get("/exceptions")).json() == []


async def test_unknown_results_come_first(
    ana: AsyncClient, submit: Submit, register, session_factory
) -> None:
    waiting = await submit(**REFUND)
    await make_overdue(session_factory, waiting.action_id)
    await ana.get("/exceptions")  # opens the expired one first
    register(run=no_answer)
    await submit()
    cases = (await ana.get("/exceptions")).json()
    assert [c["kind"] for c in cases] == ["outcome_unknown", "approval_expired"]


@pytest.mark.parametrize(
    ("status", "new_status", "kind"),
    [
        (ActionStatus.RUNNING, "outcome_unknown", "outcome_unknown"),
        (ActionStatus.RECEIVED, "failed", "never_started"),
    ],
)
async def test_after_a_power_failure(
    ana: AsyncClient,
    submit: Submit,
    session_factory,
    status: ActionStatus,
    new_status: str,
    kind: str,
) -> None:
    stuck, busy = await submit(), await submit()
    for action, age in ((stuck, 11), (busy, 9)):
        await change_action(
            session_factory,
            action.action_id,
            status=status,
            created_at=minutes_ago(age),
        )
    [case] = (await ana.get("/exceptions")).json()
    assert case["action"]["id"] == str(stuck.action_id)
    assert (case["kind"], case["action"]["status"]) == (kind, new_status)


async def test_an_action_approved_just_now_is_not_stuck(
    ana: AsyncClient, submit: Submit, session_factory
) -> None:
    action = (await submit(**REFUND)).action_id
    await ana.post(f"/approvals/{action}/approve")
    await change_action(
        session_factory,
        action,
        status=ActionStatus.RUNNING,
        created_at=minutes_ago(600),
    )
    assert (await ana.get("/exceptions")).json() == []

    async with session_factory() as session:
        await session.execute(
            update(ApprovalRequest).values(decided_at=minutes_ago(11))
        )
        await session.commit()
    assert len((await ana.get("/exceptions")).json()) == 1


# --- Work that finishes after we gave up on it --------------------------------


async def test_very_slow_checks_cannot_start_the_action_later(
    owner, submit: Submit, count_visits, register, session_factory
) -> None:
    async def slow_check(context: ActionContext) -> None:
        await change_action(
            session_factory, context.action_id, created_at=minutes_ago(11)
        )
        async with session_factory() as session:
            await find_new_problems(session)

    register(check=slow_check)
    result = await submit()
    assert result.status == "failed"
    assert await count_visits() == 0
    record = await read_record(session_factory, result.action_id)
    assert record.status == "failed"


async def test_very_slow_work_is_not_saved_after_we_gave_up(
    ana: AsyncClient, submit: Submit, count_visits, register, session_factory
) -> None:
    async def slow_booking(context: ActionContext) -> str:
        await change_action(
            session_factory, context.action_id, created_at=minutes_ago(11)
        )
        async with session_factory() as session:
            await find_new_problems(session)
        return await book_visit(context)

    register(run=slow_booking)
    assert (await submit()).status == "outcome_unknown"
    assert await count_visits() == 0
    assert len((await ana.get("/exceptions")).json()) == 1


# --- Closing ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("was_done", "status"), [(True, "confirmed"), (False, "failed")]
)
async def test_the_agent_learns_what_the_person_found(
    ana: AsyncClient,
    submit: Submit,
    unknown: dict[str, Any],
    was_done: bool,
    status: str,
) -> None:
    assert await close(ana, unknown, action_was_done=was_done) == 204
    retry = await submit(key="maria-1")
    assert (retry.status, retry.replayed) == (status, True)
    assert "A person checked" in retry.reason

    assert (await ana.get("/exceptions")).json() == []
    [closed] = (await ana.get("/exceptions/closed")).json()
    assert (closed["note"], closed["closed_by"]) == (DONE["note"], await id_of(ana))


async def test_an_unknown_result_cannot_be_closed_without_checking(
    ana: AsyncClient, unknown: dict[str, Any]
) -> None:
    assert await close(ana, unknown) == 409
    dismiss = {"resolution": "dismissed", "action_was_done": False}
    assert await close(ana, unknown, **dismiss) == 409
    assert await close(ana, unknown, action_was_done=True, note="  ") == 422
    assert len((await ana.get("/exceptions")).json()) == 1


async def test_an_expired_request_cannot_become_done(
    ana: AsyncClient, submit: Submit, session_factory
) -> None:
    waiting = await submit(**REFUND)
    await make_overdue(session_factory, waiting.action_id)
    [case] = (await ana.get("/exceptions")).json()
    assert await close(ana, case, action_was_done=True) == 409
    assert await close(ana, case, resolution="dismissed") == 204
    record = await read_record(session_factory, waiting.action_id)
    assert record.status == "expired"


async def test_two_people_closing_at_once(
    ana: AsyncClient, unknown: dict[str, Any]
) -> None:
    answers = await asyncio.gather(
        *(close(ana, unknown, action_was_done=done) for done in [True, False] * 2)
    )
    assert sorted(answers) == [204, 409, 409, 409]


async def test_a_second_closing_waits_for_the_first(
    ana: AsyncClient, unknown: dict[str, Any], session_factory
) -> None:
    async with session_factory() as session:
        await session.get_one(ExceptionCase, UUID(unknown["id"]), with_for_update=True)
        closing = asyncio.create_task(close(ana, unknown, action_was_done=True))
        await asyncio.sleep(0.3)
        assert not closing.done()
    assert await closing == 204


# --- Who is responsible -------------------------------------------------------


async def test_who_is_responsible(
    ana: AsyncClient, login: Login, unknown: dict[str, Any]
) -> None:
    async def show() -> tuple[str, bool]:
        [case] = (await ana.get("/exceptions")).json()
        return case["responsible_id"], case["is_taken"]

    carol = await login("carol@example.com", Role.ADMINISTRATOR)
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    ana_id, carol_id, bob_id = [await id_of(person) for person in (ana, carol, bob)]
    take = f"/exceptions/{unknown['id']}/take"

    # Nobody took it: the person the system reports to.
    assert await show() == (ana_id, False)
    await choose(ana, carol_id)
    assert await show() == (carol_id, False)

    # Bob takes it. Carol cannot take it from him, but the owner can.
    assert (await bob.post(take)).status_code == 204
    assert await show() == (bob_id, True)
    assert (await carol.post(take)).status_code == 409
    assert (await ana.post(take)).status_code == 204
    assert await show() == (ana_id, True)


@pytest.mark.parametrize("change", [{"is_active": False}, {"role": "technician"}])
async def test_when_the_person_who_took_it_leaves(
    ana: AsyncClient, login: Login, unknown: dict[str, Any], change: dict[str, Any]
) -> None:
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    carol = await login("carol@example.com", Role.ADMINISTRATOR)
    take = f"/exceptions/{unknown['id']}/take"
    await bob.post(take)
    await ana.patch(f"/staff/{await id_of(bob)}", json=change)

    [case] = (await ana.get("/exceptions")).json()
    assert (case["responsible_id"], case["is_taken"]) == (await id_of(ana), False)
    assert (await carol.post(take)).status_code == 204


async def test_who_may_use_the_list(
    login: Login, visitor: AsyncClient, session_factory
) -> None:
    assert (await visitor.get("/exceptions")).status_code == 401
    tom = await login("tom@example.com", Role.TECHNICIAN)
    for address in ("/exceptions", "/exceptions/closed"):
        assert (await tom.get(address)).status_code == 403
    assert (await tom.post(f"/exceptions/{uuid4()}/take")).status_code == 403
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    assert (await bob.post(f"/exceptions/{uuid4()}/take")).status_code == 404
    async with session_factory() as session:
        count = select(func.count()).select_from(ExceptionCase)
        assert await session.scalar(count) == 0
