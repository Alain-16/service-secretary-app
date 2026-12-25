"""
REFERENCE FILE - for reading only. The application never imports this file.

UNIT 2: Users and password login
BLOCK 1: The users table

WHY
    Before anyone can log in, the database needs a place to store who they are.
    It is our first table, so we also set up "migrations": small files that
    describe each change to the database's structure, in order.

    You will have one server per client, so migrations matter a lot. The same
    command brings any client's database up to date, whichever version it is on.

WHAT
    1. A User class: Python code that describes the users table.
    2. Alembic, the tool that compares our classes with the real database and
       writes the migration for us.
    3. The first migration, which creates the table.

HOW THE PIECES CONNECT
    models.py  -->  Alembic compares it  -->  migration file  -->  PostgreSQL
    (what we want)  with the database         (the change)         (real table)

FILES, IN THE ORDER TO WRITE THEM (all paths start from backend/)
    1. src/backend/platform/database.py            EXISTING - add the Base class
    2. src/backend/platform/identity/__init__.py   NEW - leave it empty
    3. src/backend/platform/identity/models.py     NEW
    4. alembic.ini and migrations/                 CREATED BY A COMMAND
    5. migrations/env.py                           REPLACE its whole content
    6. migrations/versions/..._create_users.py     CREATED BY A COMMAND
    7. README.md                                   EXISTING - closes Unit 1

NEW PACKAGES
    None. Alembic and SQLAlchemy are already installed.
"""


# =============================================================================
# FILE 1: src/backend/platform/database.py   (add to the existing file)
#
# Add the first import line below to your imports. Change your existing
# "from sqlalchemy import text" line to the second one. Add the third.
# Then put the rest above create_database_engine. Keep everything else.
# =============================================================================

from sqlalchemy import MetaData, text
from sqlalchemy.orm import DeclarativeBase

# PostgreSQL gives a name to every rule on a table, such as "email must be
# unique". These patterns make the names predictable, so that a later migration
# can find a rule by its name and change it.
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


# =============================================================================
# FILE 2: src/backend/platform/identity/__init__.py
#
# Leave it empty.
#
# Why a new folder? platform/ will also hold event delivery and logging.
# "identity" keeps everything about who a person is in one place: users,
# passwords, login and, later, Google login and roles.
# =============================================================================


# =============================================================================
# FILE 3: src/backend/platform/identity/models.py
# =============================================================================

"""Database tables for the people who can log in."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class User(Base):
    """A staff member who can log in. Customers are stored elsewhere."""

    __tablename__ = "users"

    # A rule that PostgreSQL checks on every save: the email must be lowercase.
    # Without it, Ana@shop.ca and ana@shop.ca could become two accounts.
    __table_args__ = (CheckConstraint("email = lower(email)", name="email_lowercase"),)

    # Mapped[...] tells Python the type of the value, and SQLAlchemy uses it to
    # choose the column type. A UUID is a long random ID. Unlike 1, 2, 3, nobody
    # can guess the next one.
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    email: Mapped[str] = mapped_column(unique=True)
    full_name: Mapped[str]

    # The password in scrambled form, never the password itself. "| None" means
    # it can be empty, for people who only use Google to log in.
    password_hash: Mapped[str | None]

    # When someone leaves the company we switch this off instead of deleting the
    # user, so the history of what they did stays complete.
    is_active: Mapped[bool] = mapped_column(default=True)

    # timezone=True stores an exact moment, not just a clock reading.
    # server_default=func.now() lets PostgreSQL fill in the time by itself.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# =============================================================================
# STEP 4 - Set up Alembic. Run this once, inside backend/:
#
#     uv run alembic init migrations
#
# It creates alembic.ini (Alembic's settings) and fills the migrations/ folder.
#
# Then open alembic.ini, find this line and delete it. The real address comes
# from our own settings, so it never has to be written in a file Git saves:
#
#     sqlalchemy.url = driver://user:pass@localhost/dbname
# =============================================================================


# =============================================================================
# FILE 5: migrations/env.py   (replace the whole content)
#
# Alembic runs this file each time you use it. Our version is shorter than the
# generated one because we removed a mode that we do not use.
# =============================================================================

"""Tells Alembic which database to change and which tables should exist."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

# This import looks unused, but it is needed: a table joins Base.metadata only
# when its file is imported. Every new models.py must be added here.
from backend.platform.identity import models as identity_models  # noqa: F401
from backend.platform.database import Base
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
# STEP 6 - Create the first migration. Run inside backend/:
#
#     docker compose up -d --wait
#     uv run alembic revision --autogenerate -m "create users"
#
# Open the new file in migrations/versions/ and READ it before you use it.
# Alembic writes a good draft, but it can misunderstand some changes. For
# example, it sees a renamed column as "delete one, add another", which would
# lose data.
#
# You should find two functions:
#     upgrade()     creates the users table
#     downgrade()   removes it again
#
# Then apply it to the database:
#
#     uv run alembic upgrade head
#
# "head" means the newest migration. Commit the migration file to Git: it is
# part of the code, and every client's server will need it.
# =============================================================================


# =============================================================================
# FILE 7: README.md
#
# This closes Unit 1: a short map so a new developer can find their way. We add
# a folder to it when that folder gets its first code.
# Copy only the text between the triple quotes.
# =============================================================================

README = """
# Service Secretary: backend

An AI secretary for service businesses. Each client has its own server.
The full design is in `../docs/technical-architecture.md`.

## Start it on your computer

1. Copy `.env.example` to `.env` and set the password in both lines.
2. `docker compose up -d --wait` starts PostgreSQL.
3. `uv run alembic upgrade head` creates the tables.
4. `uv run fastapi dev` starts the API. Check http://localhost:8000/health

## Project structure

| Path | Purpose |
|---|---|
| `src/backend/entrypoints/` | Starts each process and connects its parts |
| `src/backend/platform/` | What every area needs: settings and database |
| `src/backend/platform/identity/` | Users and login |
| `migrations/` | Changes to the database structure, in order |

Code flows one way: `entrypoints` uses `platform`, never the other way round.
"""


# =============================================================================
# CHECK YOUR WORK - run inside backend/
#
# 1. Look at the real table. Expected: six columns, the unique rule
#    uq_users_email and the check ck_users_email_lowercase:
#
#        docker compose exec database psql -U secretary -d secretary -c "\d users"
#
# 2. Ask Alembic whether the code and the database match.
#    Expected: "No new upgrade operations detected."
#
#        uv run alembic check
#
# 3. Prove the migration works in both directions. Expected: no errors.
#    WARNING: downgrade deletes the users table and everything in it. That is
#    fine now because it is empty. Never do this on a client's server.
#
#        uv run alembic downgrade -1
#        uv run alembic upgrade head
#
# 4. Prove PostgreSQL protects the email rule. Expected: an error that
#    mentions ck_users_email_lowercase:
#
#        docker compose exec database psql -U secretary -d secretary -c "INSERT INTO users (id, email, full_name, is_active) VALUES (gen_random_uuid(), 'Ana@shop.ca', 'Ana', true)"
#
# 5. The API still works. Expected: 200:
#
#        curl -i http://localhost:8000/health
# =============================================================================
