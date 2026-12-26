"""Logging in with a password or with Google, and logging out."""

from types import SimpleNamespace

import pytest
from conftest import PASSWORD, Login
from httpx2 import AsyncClient
from sqlalchemy import update

from backend.entrypoints.api import app
from backend.platform.identity.models import User

pytestmark = pytest.mark.anyio


async def log_in(browser: AsyncClient, email: str, password: str) -> int:
    details = {"email": email, "password": password}
    return (await browser.post("/auth/login", json=details)).status_code


async def test_visitor_is_not_logged_in(visitor: AsyncClient) -> None:
    assert (await visitor.get("/auth/me")).status_code == 401


async def test_capitals_in_email_do_not_matter(
    login: Login, visitor: AsyncClient
) -> None:
    await login("ana@example.com")
    assert await log_in(visitor, "ANA@example.com", PASSWORD) == 204
    me = (await visitor.get("/auth/me")).json()
    assert me["email"] == "ana@example.com"
    assert me["role"] == "owner"
    assert "password_hash" not in me


async def test_logout_makes_the_old_cookie_useless(login: Login) -> None:
    ana = await login("ana@example.com")
    old_cookie = {"cookie": f"login_token={ana.cookies['login_token']}"}
    assert (await ana.post("/auth/logout")).status_code == 204
    assert (await ana.get("/auth/me", headers=old_cookie)).status_code == 401


async def test_five_wrong_passwords_block_the_right_one(
    login: Login, visitor: AsyncClient
) -> None:
    await login("ana@example.com")
    for _ in range(5):
        assert await log_in(visitor, "ana@example.com", "wrong") == 401
    assert await log_in(visitor, "ana@example.com", PASSWORD) == 401


async def test_switched_off_person_loses_access_at_once(
    login: Login, session_factory
) -> None:
    ana = await login("ana@example.com")
    async with session_factory() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()
    assert (await ana.get("/auth/me")).status_code == 401
    assert await log_in(ana, "ana@example.com", PASSWORD) == 401


class PretendGoogle:
    """Gives the answer that Google would give, without the internet."""

    def __init__(self, google_id: str, email: str, email_verified: bool = True) -> None:
        self.person = SimpleNamespace(
            sub=google_id, email=email, email_verified=email_verified
        )

    async def authorize_access_token(self, request: object) -> dict[str, object]:
        return {"userinfo": vars(self.person)}


async def google_login(browser: AsyncClient, google: PretendGoogle) -> int:
    app.state.google = google
    return (await browser.get("/auth/google/callback")).status_code


async def test_google_login_is_only_for_invited_people(
    login: Login, visitor: AsyncClient
) -> None:
    await login("ana@example.com")
    stranger = PretendGoogle("1", "stranger@example.com")
    unverified = PretendGoogle("2", "ana@example.com", email_verified=False)
    ana = PretendGoogle("3", "Ana@example.com")
    ana_with_new_email = PretendGoogle("3", "new@example.com")
    somebody_with_her_old_email = PretendGoogle("4", "ana@example.com")

    assert await google_login(visitor, stranger) == 403
    assert await google_login(visitor, unverified) == 403
    assert await google_login(visitor, ana) == 303
    assert (await visitor.get("/auth/me")).json()["email"] == "ana@example.com"
    assert await google_login(visitor, ana_with_new_email) == 303
    assert await google_login(visitor, somebody_with_her_old_email) == 403
