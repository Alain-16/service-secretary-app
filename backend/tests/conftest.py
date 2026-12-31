"""Shared preparation for the tests: a separate database and test users."""

import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

import pytest
from httpx2 import ASGITransport, AsyncClient
from pydantic_ai import models
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.entrypoints import api
from backend.entrypoints.api import app
from backend.platform.identity.models import Role
from backend.platform.identity.password_links import create_password_link
from backend.platform.identity.users import create_user
from backend.platform.settings import Settings

TEST_DATABASE = "secretary_test"
PASSWORD = "correct horse battery"

# A test may never use a real model: that costs money, and the answer changes.
models.ALLOW_MODEL_REQUESTS = False

Login = Callable[..., Awaitable[AsyncClient]]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--real-models",
        action="store_true",
        help="Try the agents' examples with OpenAI. This costs money.",
    )


@pytest.fixture
def anyio_backend() -> str:
    """Run the async tests with asyncio, like the app itself."""
    return "asyncio"


@pytest.fixture(scope="session")
def test_database() -> Iterator[str]:
    """Create an empty test database. Your own data is never touched."""
    own_url = make_url(Settings().database_url.get_secret_value())
    test_url = own_url.set(database=TEST_DATABASE).render_as_string(hide_password=False)

    server = create_engine(own_url, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(
            text(f"DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)")
        )
        connection.execute(text(f"CREATE DATABASE {TEST_DATABASE}"))

    # From here on, the app itself uses the test database too.
    os.environ["DATABASE_URL"] = test_url
    # Building the tables with the real migrations tests those as well.
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    yield test_url

    del os.environ["DATABASE_URL"]
    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE {TEST_DATABASE} WITH (FORCE)"))
    server.dispose()


@pytest.fixture
async def session_factory(
    test_database: str, anyio_backend: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Start the app with empty tables, and return its database sessions."""
    # Also with the keys in your .env, a test may never use your calendars or send a text.
    monkeypatch.setattr(api, "register_booking", lambda calendar: None)
    monkeypatch.setattr(api, "register_texting", lambda settings: None)
    async with app.router.lifespan_context(app):
        app.state.calendar = None
        async with app.state.session_factory() as session:
            assert (await session.scalar(text("SELECT current_database()"))) == (
                TEST_DATABASE
            )
            await session.execute(
                text("TRUNCATE users, conversations, outbox_events CASCADE")
            )
            await session.commit()
        yield app.state.session_factory


@pytest.fixture
async def visitor(session_factory: object) -> AsyncIterator[AsyncClient]:
    """A browser in which nobody is logged in."""
    async with new_browser() as browser:
        yield browser


def new_browser() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")


def token_in(link: str) -> str:
    found = re.search(r"#token=(\S+)", link)
    assert found is not None
    return found[1]


@pytest.fixture
async def login(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[Login]:
    """A function that creates a person and returns their logged-in browser."""
    browsers: list[AsyncClient] = []

    async def create_and_log_in(email: str, role: Role = Role.OWNER) -> AsyncClient:
        async with session_factory() as session:
            user = await create_user(session, email, "Test Person", role)
            link = await create_password_link(session, user, "https://test")
        browser = new_browser()
        browsers.append(browser)
        details = {"token": token_in(link), "password": PASSWORD}
        assert (await browser.post("/auth/password", json=details)).is_success
        details = {"email": email, "password": PASSWORD}
        assert (await browser.post("/auth/login", json=details)).is_success
        return browser

    yield create_and_log_in
    for browser in browsers:
        await browser.aclose()
