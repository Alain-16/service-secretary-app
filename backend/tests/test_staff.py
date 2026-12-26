"""Inviting and managing staff."""

import asyncio

import pytest
from conftest import PASSWORD, Login, token_in
from httpx2 import AsyncClient

from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role
from backend.platform.identity.staff import check_another_owner_remains
from backend.platform.identity.users import find_user_by_email

pytestmark = pytest.mark.anyio


async def id_of(browser: AsyncClient) -> str:
    return (await browser.get("/auth/me")).json()["id"]


async def test_invited_person_chooses_a_password_once(
    login: Login, visitor: AsyncClient
) -> None:
    owner = await login("ana@example.com")
    details = {"email": "tom@example.com", "full_name": "Tom", "role": "technician"}
    invitation = await owner.post("/staff", json=details)
    assert invitation.status_code == 201
    assert (await owner.post("/staff", json=details)).status_code == 409

    token = token_in(invitation.json()["password_link"])
    new_password = {"token": token, "password": PASSWORD}
    answers = await asyncio.gather(
        *(visitor.post("/auth/password", json=new_password) for _ in range(4))
    )
    assert sorted(a.status_code for a in answers) == [204, 400, 400, 400]


async def test_technician_cannot_manage_staff(login: Login) -> None:
    tom = await login("tom@example.com", Role.TECHNICIAN)
    promotion = {"role": "owner"}
    assert (await tom.get("/staff")).status_code == 403
    assert (
        await tom.patch(f"/staff/{await id_of(tom)}", json=promotion)
    ).status_code == 403


async def test_administrator_cannot_touch_owners(login: Login) -> None:
    owner_id = await id_of(await login("ana@example.com"))
    admin = await login("bob@example.com", Role.ADMINISTRATOR)
    admin_id = await id_of(admin)

    link = await admin.post(f"/staff/{owner_id}/password-link")
    switch_off = await admin.patch(f"/staff/{owner_id}", json={"is_active": False})
    promote_self = await admin.patch(f"/staff/{admin_id}", json={"role": "owner"})
    assert {a.status_code for a in (link, switch_off, promote_self)} == {403}


async def test_the_last_owner_cannot_be_removed(login: Login) -> None:
    ana = await login("ana@example.com")
    alone = await ana.patch(f"/staff/{await id_of(ana)}", json={"is_active": False})
    assert alone.status_code == 409


async def test_two_owners_cannot_remove_each_other(
    login: Login, session_factory
) -> None:
    await login("ana@example.com")
    await login("bob@example.com")

    async with session_factory() as first, session_factory() as second:
        ana = await find_user_by_email(first, "ana@example.com")
        bob = await find_user_by_email(second, "bob@example.com")

        # The first change is allowed, but it is not saved yet.
        await check_another_owner_remains(first, ana)
        ana.role = Role.TECHNICIAN
        await first.flush()

        # So the second change has to wait for it...
        removing_bob = asyncio.create_task(check_another_owner_remains(second, bob))
        await asyncio.sleep(0.2)
        assert not removing_bob.done()

        # ...and is refused once the first one is saved.
        await first.commit()
        with pytest.raises(ConflictError):
            await removing_bob


async def test_switching_on_again_does_not_revive_old_access(login: Login) -> None:
    owner = await login("ana@example.com")
    tom = await login("tom@example.com", Role.TECHNICIAN)
    tom_id = await id_of(tom)
    await owner.patch(f"/staff/{tom_id}", json={"is_active": False})
    await owner.patch(f"/staff/{tom_id}", json={"is_active": True})
    assert (await tom.get("/auth/me")).status_code == 401
