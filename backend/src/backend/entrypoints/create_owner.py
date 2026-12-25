"""Command for a new server: python -m backend.entrypoints.create_owner"""

import asyncio

from pydantic import validate_email

from backend.platform.database import create_database_engine, create_session_factory
from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role
from backend.platform.identity.password_links import create_password_link
from backend.platform.identity.users import create_user, find_user_by_email
from backend.platform.settings import Settings


async def create_owner() -> None:
    settings = Settings()
    engine = create_database_engine(settings.database_url.get_secret_value())
    try:
        async with create_session_factory(engine)() as session:
            # validate_email returns a display name and the address. It raises
            # a ValueError if the address is not valid.
            _, email = validate_email(input("Owner's email: "))

            # If the user exists, we only make a new link. This helps an owner
            # who forgot their password. It never changes the user's role.
            user = await find_user_by_email(session, email)
            if user is None:
                full_name = input("Owner's full name: ")
                user = await create_user(session, email, full_name, Role.OWNER)

            link = await create_password_link(session, user, settings.public_url)
            print(f"\n{user.full_name} <{user.email}>, role: {user.role}")
            print(f"Link to choose a password (works once, for 3 days):\n{link}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(create_owner())
    except (ValueError, ConflictError) as error:
        raise SystemExit(f"Stopped: {error}") from error
