import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.platform.identity.models import User, UserLogin
from backend.platform.identity.passwords import hash_password, is_password_correct
from backend.platform.identity.users import find_user_by_email, normalize_email

LOGIN_LIFETIME = timedelta(days=7)
MAX_WRONG_PASSWORDS = 5
LOCK_TIME = timedelta(minutes=15)

# The hash of a random password that nobody knows. See log_in_with_password.
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe())


def hash_token(token: str) -> str:
    """Scramble a login code for storage.

    SHA-256 is fast, unlike Argon2. That is fine here: the code is 43 random
    characters, so guessing it is impossible at any speed.
    """
    return hashlib.sha256(token.encode()).hexdigest()


async def start_login(session: AsyncSession, user: User) -> str:
    """Save a new login and return the secret code for the cookie."""
    now = datetime.now(UTC)
    token = secrets.token_urlsafe(32)

    # Clean up this person's old logins, so the table does not grow forever.
    await session.execute(
        delete(UserLogin).where(
            UserLogin.user_id == user.id, UserLogin.expires_at <= now
        )
    )
    session.add(
        UserLogin(
            token_hash=hash_token(token),
            user_id=user.id,
            expires_at=now + LOGIN_LIFETIME,
        )
    )
    await session.commit()
    return token


async def log_in_with_password(
    session: AsyncSession, email: str, password: str
) -> str | None:
    """Return a new login code, or None if this person may not log in."""
    now = datetime.now(UTC)

    # with_for_update() locks this user's row until we commit. If someone sends
    # many guesses at the same moment, they are checked one after the other, so
    # each wrong guess is counted.
    user = await session.scalar(
        select(User).where(User.email == normalize_email(email)).with_for_update()
    )

    password_hash = None
    if user is not None and user.is_active:
        is_locked = (
            user.login_locked_until is not None and user.login_locked_until > now
        )
        if not is_locked:
            password_hash = user.password_hash

    # We check a password even when there is nobody to log in. Otherwise a very
    # fast answer would reveal that the email has no account here.
    # Argon2 is slow, so to_thread runs it on the side, and the API can keep
    # answering other people meanwhile.
    is_correct = await asyncio.to_thread(
        is_password_correct, password, password_hash or DUMMY_PASSWORD_HASH
    )

    if user is None or password_hash is None:
        return None

    if not is_correct:
        user.failed_login_count += 1
        if user.failed_login_count >= MAX_WRONG_PASSWORDS:
            user.login_locked_until = now + LOCK_TIME
            user.failed_login_count = 0
        await session.commit()
        return None

    user.failed_login_count = 0
    user.login_locked_until = None
    return await start_login(session, user)


async def log_in_with_google(
    session: AsyncSession, google_account_id: str, email: str
) -> str | None:
    """Return a new login code, or None if this person was not invited."""
    user = await session.scalar(
        select(User).where(User.google_account_id == google_account_id)
    )

    if user is None:
        # First Google login: find the invited person by email, then remember
        # their Google ID. If another Google account is already linked to this
        # user, we refuse.
        user = await find_user_by_email(session, email)
        if user is None or user.google_account_id is not None:
            return None
        user.google_account_id = google_account_id

    if not user.is_active:
        return None
    return await start_login(session, user)


async def find_logged_in_user(session: AsyncSession, token: str) -> User | None:
    """Return the person this login code belongs to, if it is still valid."""
    return await session.scalar(
        select(User)
        .join(UserLogin)
        .where(
            UserLogin.token_hash == hash_token(token),
            UserLogin.expires_at > datetime.now(UTC),
            # Switching a user off ends their access at once.
            User.is_active,
        )
    )


async def end_login(session: AsyncSession, token: str) -> None:
    """Delete the login, so its code stops working immediately."""
    await session.execute(
        delete(UserLogin).where(UserLogin.token_hash == hash_token(token))
    )
    await session.commit()
