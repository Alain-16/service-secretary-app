"""
REFERENCE FILE - for reading only. The application never imports this file.

UNIT 1: API connected to PostgreSQL
BLOCK 1: PostgreSQL and settings

WHY
    The app needs a database, and it needs to know the database's address and
    password. Those values differ between your computer and the real server, and
    the password must stay secret. So they live outside the code, in a file
    called .env that Git never saves.

WHAT
    1. A PostgreSQL database running in Docker on your computer.
    2. A settings file that reads the database address and stops the app
       immediately if it is missing.

HOW THE PIECES CONNECT
    .env  -->  compose.yaml   uses POSTGRES_PASSWORD to create the database
    .env  -->  settings.py    uses DATABASE_URL to know where the database is

FILES, IN THE ORDER TO WRITE THEM (all paths start from backend/)
    1. .gitignore                          EXISTING - add lines
    2. .env.example                        NEW
    3. .env                                NEW - never commit
    4. compose.yaml                        NEW
    5. src/backend/platform/__init__.py    NEW - leave it empty
    6. src/backend/platform/settings.py    NEW

Files 1 to 4 are not Python, so they are shown below inside triple quotes.
Copy only the text between the quotes.
"""


# =============================================================================
# STEP 0 - Install the settings package. Run this inside backend/:
#
#     uv add pydantic-settings
#
# It is already on your computer because FastAPI brought it in. Adding it
# ourselves records that OUR code uses it, so it stays if FastAPI drops it.
# =============================================================================


# =============================================================================
# FILE 1: .gitignore   (add these lines at the end)
#
# Do this first, so the password file can never be committed by accident.
# =============================================================================

GITIGNORE_LINES = """
# Secrets
.env
"""


# =============================================================================
# FILE 2: .env.example
#
# This file IS committed. It shows a new developer which values are needed,
# without revealing any real password.
# =============================================================================

ENV_EXAMPLE = """
# Copy this file to .env and replace change-me in BOTH lines with one password.
# Use only letters and numbers: symbols such as @ or / break the address.

# Used by compose.yaml to create the database.
POSTGRES_PASSWORD=change-me

# Used by the app to find the database.
# Shape: driver://user:password@host:port/database
DATABASE_URL=postgresql+psycopg://secretary:change-me@localhost:5433/secretary
"""


# =============================================================================
# FILE 3: .env
#
# Create it with:   cp .env.example .env
# Then replace change-me in both lines with the same password.
# =============================================================================


# =============================================================================
# FILE 4: compose.yaml
#
# Tells Docker which programs to run. We need only one: PostgreSQL.
# =============================================================================

COMPOSE_YAML = """
services:
  database:
    # The version is fixed so every developer runs the same PostgreSQL.
    image: postgres:17
    environment:
      POSTGRES_USER: secretary
      POSTGRES_DB: secretary
      # Read from .env. The text after :? is the error shown if it is missing.
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}
    ports:
      # Port 5433 on your computer leads to port 5432 inside the container.
      # 127.0.0.1 means only this computer can connect.
      - "127.0.0.1:5433:5432"
    volumes:
      # Keeps the data when the container is stopped or replaced.
      - database_data:/var/lib/postgresql/data
    healthcheck:
      # Asks PostgreSQL every 5 seconds whether it is ready for connections.
      test: ["CMD-SHELL", "pg_isready -U secretary -d secretary"]
      interval: 5s
      timeout: 3s
      retries: 10

volumes:
  database_data:
"""


# =============================================================================
# FILE 5: src/backend/platform/__init__.py
#
# Leave it empty. It marks the folder as a Python package, which lets other
# files write:  from backend.platform.settings import Settings
# =============================================================================


# =============================================================================
# FILE 6: src/backend/platform/settings.py
#
# It belongs in platform/ because every part of the system needs settings, and
# platform is the one area that all the others are allowed to import.
# =============================================================================

"""Reads the application's settings from the environment and checks them."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Every value the app needs from outside the code.

    BaseSettings fills each field from an environment variable with the same
    name, so database_url is filled from DATABASE_URL.
    """

    model_config = SettingsConfigDict(
        # Also read values from .env in the folder where the app is started.
        # A real environment variable wins over the same name in .env.
        env_file=".env",
        # Treat "DATABASE_URL=" with nothing after it as missing.
        env_ignore_empty=True,
        # .env also holds POSTGRES_PASSWORD, which only Docker needs. Without
        # this line, that extra value would cause an error.
        extra="ignore",
    )

    # There is no default value, so the app cannot start without it.
    # SecretStr prints as ********** so the password does not end up in logs.
    database_url: SecretStr


# =============================================================================
# CHECK YOUR WORK - run these inside backend/
#
# 1. Start the database. After a few seconds, STATUS should say "healthy":
#
#        docker compose up -d
#        docker compose ps
#
# 2. Read the settings. The address must appear as stars:
#
#        uv run python -c "from backend.platform.settings import Settings; print(Settings())"
#
#    Expected:  database_url=SecretStr('**********')
#
# 3. Prove that a missing address stops the app:
#
#        DATABASE_URL= uv run --directory /tmp --project "$PWD" python -c "from backend.platform.settings import Settings; Settings()"
#
#    Expected: an error that says "database_url" and "Field required". It runs
#    from /tmp so that your .env file is not found.
#
# 4. Check that Git ignores the password file. This should print ".env":
#
#        git check-ignore .env
#
# GOOD TO KNOW
#
# - PostgreSQL uses POSTGRES_PASSWORD only the FIRST time it starts, when it
#   creates the database. Changing it in .env later has no effect on the
#   existing database.
#
# - The user "secretary" is a superuser: it is allowed to do everything, and it
#   skips PostgreSQL's tenant isolation rules. That is fine for now. When we
#   build tenant isolation, the app will get its own limited user.
#
# - Settings does not check that the address works. Block 2 opens the real
#   connection.
# =============================================================================
