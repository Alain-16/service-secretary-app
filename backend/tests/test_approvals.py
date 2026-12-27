"""Waiting actions: who decides, what happens then, and when it is too late."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from conftest import PASSWORD, Login
from httpx2 import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from test_gateway import (  # noqa: F401  (pytest finds the fixtures by name)
    Submit,
    count_visits,
    owner,
    read_record,
    register,
    submit,
)

from backend.control.contract import ActionStatus, StaffActor
from backend.control.gateway.definitions import ActionContext
from backend.control.models import ActionRecord, ApprovalRequest
from backend.platform.errors import ConflictError
from backend.platform.events.models import OutboxEvent
from backend.platform.identity.models import Role, User
from backend.platform.identity.staff import choose_approver
from backend.platform.identity.users import find_user_by_email

# The fixtures imported above are used as arguments with the same name.
# ruff: noqa: F811

pytestmark = pytest.mark.anyio

REFUND = {"action": "issue_refund", "key": "refund-1"}


@pytest.fixture
async def ana(owner: User, visitor: AsyncClient) -> AsyncClient:
    """The owner's browser."""
    details = {"email": owner.email, "password": PASSWORD}
    assert (await visitor.post("/auth/login", json=details)).is_success
    return visitor


async def id_of(browser: AsyncClient) -> str:
    return (await browser.get("/auth/me")).json()["id"]


async def choose(owner_browser: AsyncClient, user_id: str | None) -> int:
    answer = await owner_browser.put("/staff/approver", json={"user_id": user_id})
    return answer.status_code


async def make_overdue(session_factory, action_id: UUID) -> None:
    async with session_factory() as session:
        await session.execute(
            update(ApprovalRequest)
            .where(ApprovalRequest.action_id == action_id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


# --- Approve and decline ------------------------------------------------------


async def test_the_owner_sees_the_exact_action_and_approves_it(
    ana: AsyncClient, submit: Submit, count_visits, session_factory
) -> None:
    waiting = await submit(**REFUND)
    assert waiting.status == "needs_approval"

    [shown] = (await ana.get("/approvals")).json()
    assert shown["id"] == str(waiting.action_id)
    assert (shown["description"], shown["is_critical"]) == ("Pay money back", True)
    assert (shown["agent"], shown["input"]) == (
        "receptionist",
        {"day": "monday", "minutes": 60},
    )
    left = datetime.fromisoformat(shown["approval"]["expires_at"]) - datetime.now(UTC)
    assert timedelta(hours=23) < left <= timedelta(hours=24)

    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "confirmed"
    assert await count_visits() == 1
    assert (await ana.get("/approvals")).json() == []

    [done] = (await ana.get("/actions")).json()
    assert done["approval"]["answer"] == "approved"
    assert done["approval"]["decided_by"] == await id_of(ana)

    # The agent that asked learns the result by sending the same key again.
    retry = await submit(**REFUND)
    assert (retry.status, retry.replayed) == ("confirmed", True)
    # And the visit still belongs to the call that started it.
    record = await read_record(session_factory, waiting.action_id)
    async with session_factory() as session:
        event = (await session.scalars(select(OutboxEvent))).one()
    assert event.correlation_id == record.correlation_id


async def test_declined_means_never(
    ana: AsyncClient, submit: Submit, count_visits
) -> None:
    waiting = await submit(**REFUND)
    address = f"/approvals/{waiting.action_id}"
    note = {"note": "Maria already got her money"}
    assert (await ana.post(f"{address}/decline", json=note)).status_code == 204
    assert (await ana.post(f"{address}/approve")).status_code == 409

    retry = await submit(**REFUND)
    assert retry.status == "declined"
    assert "Maria" not in retry.reason  # the note is only for the staff
    [action] = (await ana.get("/actions")).json()
    assert action["approval"]["note"] == note["note"]
    assert action["finished_at"] is not None
    assert await count_visits() == 0


async def test_five_clicks_at_once_do_it_once(
    ana: AsyncClient, submit: Submit, count_visits
) -> None:
    waiting = await submit(**REFUND)
    address = f"/approvals/{waiting.action_id}/approve"
    answers = await asyncio.gather(*(ana.post(address) for _ in range(5)))
    assert sorted(a.status_code for a in answers) == [200, 409, 409, 409, 409]
    assert await count_visits() == 1


async def test_a_second_click_waits_for_the_first(
    ana: AsyncClient, submit: Submit, count_visits, session_factory
) -> None:
    waiting = await submit(**REFUND)
    async with session_factory() as session:
        # Someone else is declining it at this moment, but it is not saved yet.
        record = await session.get_one(
            ActionRecord, waiting.action_id, with_for_update=True
        )
        record.status = ActionStatus.DECLINED
        await session.flush()
        click = asyncio.create_task(ana.post(f"/approvals/{record.id}/approve"))
        await asyncio.sleep(0.3)
        assert not click.done()
        await session.commit()
    assert (await click).status_code == 409
    assert await count_visits() == 0


async def test_all_checks_run_again_after_approval(
    ana: AsyncClient, submit: Submit, count_visits, register
) -> None:
    waiting = await submit(**REFUND)

    async def slot_is_gone(context: ActionContext) -> None:
        raise ConflictError("This time was taken in the meantime.")

    register(check=slot_is_gone)
    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "rejected"
    assert "in the meantime" in answer.json()["reason"]
    assert await count_visits() == 0


async def test_approving_an_unknown_or_finished_action(
    ana: AsyncClient, submit: Submit, count_visits
) -> None:
    assert (await ana.post(f"/approvals/{uuid4()}/approve")).status_code == 404
    done = await submit()
    answer = await ana.post(f"/approvals/{done.action_id}/approve")
    assert answer.status_code == 409
    assert await count_visits() == 1


# --- Too late -----------------------------------------------------------------


async def test_silence_never_approves(
    ana: AsyncClient, submit: Submit, count_visits, session_factory
) -> None:
    waiting = await submit(**REFUND)
    await make_overdue(session_factory, waiting.action_id)

    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.status_code == 409
    assert "expired" in answer.json()["detail"]
    retry = await submit(**REFUND)
    assert retry.status == "expired"
    assert await count_visits() == 0


async def test_the_list_closes_only_overdue_requests(
    ana: AsyncClient, submit: Submit, session_factory
) -> None:
    late, on_time = await submit(**REFUND), await submit(action="issue_refund")
    await make_overdue(session_factory, late.action_id)
    [shown] = (await ana.get("/approvals")).json()
    assert shown["id"] == str(on_time.action_id)


@pytest.mark.parametrize("hours", [2, 48])
async def test_a_request_expires_before_the_visit_starts(
    owner: User, submit: Submit, register, session_factory, hours: int
) -> None:
    start = datetime.now(UTC) + timedelta(hours=hours)

    async def find_start(context: ActionContext) -> datetime:
        return start

    register(find_deadline=find_start)
    waiting = await submit(**REFUND)
    record = await read_record(session_factory, waiting.action_id)
    if hours < 24:
        assert record.approval.expires_at == start
    else:
        assert record.approval.expires_at < start - timedelta(hours=23)


# --- Who decides --------------------------------------------------------------


async def test_only_the_chosen_administrator_decides(
    ana: AsyncClient, login: Login, submit: Submit
) -> None:
    carol = await login("carol@example.com", Role.ADMINISTRATOR)
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)
    waiting = await submit(**REFUND)
    address = f"/approvals/{waiting.action_id}"
    assert await choose(ana, await id_of(carol)) == 204

    assert (await bob.get("/approvals")).status_code == 200  # may look
    assert (await tom.get("/approvals")).status_code == 403
    for person in (bob, tom):
        assert (await person.post(f"{address}/approve")).status_code == 403
        assert (await person.post(f"{address}/decline", json={})).status_code == 403
    assert (await carol.post(f"{address}/approve")).json()["status"] == "confirmed"

    # The owner changes their mind. It counts from the next click on.
    another = await submit(action="issue_refund")
    assert await choose(ana, None) == 204
    answer = await carol.post(f"/approvals/{another.action_id}/approve")
    assert answer.status_code == 403


async def test_the_approvers_own_click_is_the_approval(
    owner: User, submit: Submit, register
) -> None:
    register(roles=frozenset({Role.ADMINISTRATOR}))
    chosen = StaffActor(owner.id, Role.ADMINISTRATOR, is_approver=True)
    other = StaffActor(owner.id, Role.ADMINISTRATOR)
    assert (await submit(chosen, action="issue_refund")).status == "confirmed"
    assert (await submit(other, action="issue_refund")).status == "needs_approval"


async def test_who_can_be_chosen_and_by_whom(ana: AsyncClient, login: Login) -> None:
    carol = await login("carol@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)
    assert await choose(carol, await id_of(carol)) == 403
    assert await choose(ana, await id_of(tom)) == 409
    assert await choose(ana, str(uuid4())) == 404


async def test_choosing_someone_else_replaces_the_first(
    ana: AsyncClient, login: Login
) -> None:
    carol = await id_of(await login("carol@example.com", Role.ADMINISTRATOR))
    bob = await id_of(await login("bob@example.com", Role.ADMINISTRATOR))
    for chosen in (carol, bob, bob):
        assert await choose(ana, chosen) == 204
        staff = (await ana.get("/staff")).json()
        assert [p["id"] for p in staff if p["is_approver"]] == [chosen]


async def test_a_colleague_cannot_take_over_the_approver(
    ana: AsyncClient, login: Login
) -> None:
    carol = await id_of(await login("carol@example.com", Role.ADMINISTRATOR))
    bob = await login("bob@example.com", Role.ADMINISTRATOR)
    await choose(ana, carol)
    assert (await bob.post(f"/staff/{carol}/password-link")).status_code == 403
    switch_off = await bob.patch(f"/staff/{carol}", json={"is_active": False})
    assert switch_off.status_code == 403
    assert (await ana.post(f"/staff/{carol}/password-link")).status_code == 200


@pytest.mark.parametrize(
    ("change", "back"),
    [
        ({"role": "technician"}, {"role": "administrator"}),
        ({"is_active": False}, {"is_active": True}),
    ],
)
async def test_a_returning_administrator_must_be_chosen_again(
    ana: AsyncClient, login: Login, change: dict, back: dict
) -> None:
    carol = await id_of(await login("carol@example.com", Role.ADMINISTRATOR))
    await choose(ana, carol)
    for details in (change, back):
        answer = await ana.patch(f"/staff/{carol}", json=details)
        assert answer.json()["is_approver"] is False


async def test_the_database_itself_allows_one_approver(
    login: Login, session_factory
) -> None:
    await login("bob@example.com", Role.ADMINISTRATOR)
    await login("carol@example.com", Role.ADMINISTRATOR)
    await login("tom@example.com", Role.TECHNICIAN)
    for who in (User.role == Role.ADMINISTRATOR, User.role == Role.TECHNICIAN):
        async with session_factory() as session:
            with pytest.raises(IntegrityError):
                await session.execute(update(User).where(who).values(is_approver=True))


async def test_two_owners_choosing_at_once(login: Login, session_factory) -> None:
    await login("ana@example.com")
    await login("bob@example.com", Role.ADMINISTRATOR)
    await login("carol@example.com", Role.ADMINISTRATOR)

    async def pick(email: str) -> None:
        async with session_factory() as session:
            boss = await find_user_by_email(session, "ana@example.com")
            chosen = await find_user_by_email(session, email)
            await choose_approver(session, boss, chosen)

    await asyncio.gather(*(pick(f"{n}@example.com") for n in ["bob", "carol"] * 3))
    async with session_factory() as session:
        count = select(func.count()).select_from(User).where(User.is_approver)
        assert await session.scalar(count) == 1


async def test_a_request_from_someone_who_left(
    ana: AsyncClient, login: Login, submit: Submit, count_visits
) -> None:
    dan = await id_of(await login("dan@example.com", Role.DISPATCHER))
    waiting = await submit(StaffActor(UUID(dan), Role.DISPATCHER), **REFUND)
    await ana.patch(f"/staff/{dan}", json={"is_active": False})
    address = f"/approvals/{waiting.action_id}"
    assert (await ana.post(f"{address}/approve")).status_code == 409
    assert (await ana.post(f"{address}/decline", json={})).status_code == 204
    assert await count_visits() == 0


async def test_the_role_of_today_counts(
    ana: AsyncClient, login: Login, submit: Submit, count_visits
) -> None:
    dan = await id_of(await login("dan@example.com", Role.DISPATCHER))
    waiting = await submit(StaffActor(UUID(dan), Role.DISPATCHER), **REFUND)
    await ana.patch(f"/staff/{dan}", json={"role": "technician"})
    answer = await ana.post(f"/approvals/{waiting.action_id}/approve")
    assert answer.json()["status"] == "rejected"
    assert await count_visits() == 0
