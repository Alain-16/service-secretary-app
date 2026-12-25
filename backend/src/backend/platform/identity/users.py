"""Creates and finds the people who can log in."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.errors import ConflictError
from backend.platform.identity.models import Role, User


def normalize_email(email: str) -> str:
    """Remove outer spaces and capitals, so one person has one spelling."""
    return email.strip().lower()


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(
        select(User).where(User.email == normalize_email(email))
    )


async def create_user(
    session: AsyncSession, email: str, full_name: str, role: Role
) -> User:
    """Save a new user. They choose their own password later, with a link.

    Raises ConflictError if the email is already used.
    """
    user = User(email=normalize_email(email), full_name=full_name.strip(), role=role)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as error:
        # PostgreSQL refused, because emails must be unique. Letting the
        # database decide is safer than looking first: two people could invite
        # the same person at the same moment, and both would find nothing.
        await session.rollback()
        raise ConflictError("A user with this email already exists.") from error
    return user
