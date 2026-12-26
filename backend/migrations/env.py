from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

from backend.platform.database import Base

# This import looks unused, but it is needed: a table joins Base.metadata only
# when its file is imported. Every new models.py must be added here.
from backend.platform.events import models as event_models  # noqa: F401
from backend.platform.identity import models as identity_models  # noqa: F401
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
