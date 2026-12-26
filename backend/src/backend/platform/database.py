import logging
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import MetaData, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS = 5

# Predictable names for the rules on our tables, so migrations can find them.
CONSTRAINT_NAMES = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """The parent of every table class. Alembic reads its list of tables."""

    metadata = MetaData(naming_convention=CONSTRAINT_NAMES)


def create_database_engine(database_url: str) -> AsyncEngine:
    """Build the engine. It does not connect until the first query."""
    return create_async_engine(
        database_url,
        pool_pre_ping=True,
        # Keep the values we save, such as names, out of error messages.
        hide_parameters=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )


async def is_database_reachable(engine: AsyncEngine) -> bool:
    """Return True if the database answers a very small query."""
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except OperationalError as error:
        logger.warning("Database is not reachable: %s", error)
        return False
    return True


# --- NEW in Block 2 -----------------------------------------------------------


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Build the object that opens database sessions.

    A session is one conversation with the database: it loads records, notices
    what we change, and saves everything together when we call commit().
    """
    # By default, SQLAlchemy forgets the loaded values after each commit and
    # reads them again when needed. That hidden reading fails in async code, so
    # we ask it to keep the values.
    return async_sessionmaker(engine, expire_on_commit=False)


async def open_database_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Give each API request its own session, and close it afterwards."""
    async with request.app.state.session_factory() as session:
        yield session


# An endpoint that writes "session: DatabaseSession" receives an open session.
# FastAPI calls open_database_session for us. This is called a "dependency".
DatabaseSession = Annotated[AsyncSession, Depends(open_database_session)]
