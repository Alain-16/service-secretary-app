import logging

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy import MetaData, text
from sqlalchemy.orm import DeclarativeBase

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS = 5


def create_database_engine(database_url: str) -> AsyncEngine:

    return create_async_engine(
        database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )


async def is_database_reachable(engine: AsyncEngine) -> bool:
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except OperationalError as error:
        logger.warning("Database is not reachable: %s", error)
        return False

    return True

CONSTRAINT_NAMES = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """The parent of every table class.

    Each class that inherits from Base is added to one shared list, called
    Base.metadata. Alembic reads that list to know which tables should exist.
    """

    metadata = MetaData(naming_convention=CONSTRAINT_NAMES)