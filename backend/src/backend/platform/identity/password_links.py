"""Creates and uses the links with which people choose their password."""

import asyncio
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.errors import ConflictError
from backend.platform.identity.logins import hash_token
from backend.platform.identity.models import PasswordLink, User, UserLogin
from backend.platform.identity.passwords import hash_password

LINK_LIFETIME = timedelta(days=3)


async def create_password_link(
    session: AsyncSession, user: User, public_url: str
) -> str:
    """Return a new link for this person. Their older links stop working."""
    if not user.is_active:
        raise ConflictError("This user is switched off.")

    token = secrets.token_urlsafe(32)
    await session.execute(delete(PasswordLink).where(PasswordLink.user_id == user.id))
    session.add(
        PasswordLink(
            token_hash=hash_token(token),
            user_id=user.id,
            expires_at=datetime.now(UTC) + LINK_LIFETIME,
        )
    )
    await session.commit()

    # Browsers never send the part after "#" to a server. So the secret does
    # not end up in server logs. Our set-password page will read it.
    return f"{public_url}/set-password#token={token}"


async def set_password_with_link(
    session: AsyncSession, token: str, password: str
) -> bool:
    """Save the new password. Returns False if the link cannot be used."""
    # Delete the link and learn whose it was, in one step. If the same link is
    # used twice at the same moment, only one of the two finds it.
    user_id = await session.scalar(
        delete(PasswordLink)
        .where(
            PasswordLink.token_hash == hash_token(token),
            PasswordLink.expires_at > datetime.now(UTC),
        )
        .returning(PasswordLink.user_id)
    )
    if user_id is None:
        return False

    user = await session.get_one(User, user_id)
    user.password_hash = await asyncio.to_thread(hash_password, password)
    user.failed_login_count = 0
    user.login_locked_until = None

    # Log this person out everywhere. If someone else knew the old password,
    # they lose their access now.
    await session.execute(delete(UserLogin).where(UserLogin.user_id == user_id))
    await session.commit()
    return True
