"""Saving, correcting and publishing versions of the rulebook."""

import logging
from collections.abc import Sequence
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.models import PolicyVersion, VersionStatus
from backend.business_setup.paths import (
    has_place,
    is_inside,
    is_known,
    replace_value,
)
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.sources import (
    Conflict,
    PersonNote,
    SourceNote,
)
from backend.platform.errors import ConflictError, NotAllowedError
from backend.platform.identity.models import Role, User

logger = logging.getLogger(__name__)

EDITOR_ROLES = {Role.OWNER, Role.ADMINISTRATOR}
OUTDATED = (
    "Other rules were published after this work started. Continuing would undo "
    "them. Start again from the current rules."
)

# Checks a whole list of notes, in the way a class checks one object.
SOURCE_NOTES = TypeAdapter(list[SourceNote])


def check_may_edit(user: User) -> None:
    if user.role not in EDITOR_ROLES:
        raise NotAllowedError("Only owners and administrators can prepare rules.")


def read_notes(version: PolicyVersion) -> list[SourceNote]:
    return SOURCE_NOTES.validate_python(version.sources)


async def find_published_version(session: AsyncSession) -> PolicyVersion | None:
    return await session.scalar(
        select(PolicyVersion).where(PolicyVersion.status == VersionStatus.PUBLISHED)
    )


async def list_versions(session: AsyncSession) -> list[PolicyVersion]:
    """Return every version, newest first."""
    return list(
        await session.scalars(
            select(PolicyVersion).order_by(PolicyVersion.number.desc())
        )
    )


async def check_is_current(session: AsyncSession, based_on: int | None) -> None:
    """Stop if the rules changed since the work on a draft started."""
    published = await find_published_version(session)
    if based_on != (published.number if published else None):
        raise ConflictError(OUTDATED)


async def save_draft(
    session: AsyncSession,
    author: User,
    rulebook: Rulebook,
    sources: Sequence[SourceNote],
    conflicts: list[Conflict],
    based_on: int | None,
) -> PolicyVersion:
    """Save a complete rulebook as a new draft. Agents do not see it yet.

    based_on is the version that was published when the work started.
    """
    check_may_edit(author)
    await check_is_current(session, based_on)
    draft = PolicyVersion(
        rulebook=rulebook.model_dump(mode="json"),
        sources=[note.model_dump(mode="json") for note in sources],
        conflicts=[conflict.model_dump(mode="json") for conflict in conflicts],
        based_on=based_on,
        created_by=author.id,
    )
    session.add(draft)
    await session.commit()
    return draft


async def copy_version(
    session: AsyncSession, author: User, version: PolicyVersion
) -> PolicyVersion:
    """Copy old rules to a new draft, on purpose, to go back to them."""
    check_may_edit(author)
    published = await find_published_version(session)
    draft = PolicyVersion(
        rulebook=version.rulebook,
        sources=version.sources,
        conflicts=version.conflicts,
        based_on=published.number if published else None,
        created_by=author.id,
    )
    session.add(draft)
    await session.commit()
    return draft


async def correct_version(
    session: AsyncSession,
    author: User,
    version: PolicyVersion,
    where: str,
    value: Any,
) -> PolicyVersion:
    """Fill a gap, settle a conflict or fix a mistake, in a new draft.

    Raises a KeyError if the address does not exist, and a ValidationError if
    the value does not fit there.
    """
    check_may_edit(author)
    is_live = version.status is VersionStatus.PUBLISHED
    based_on = version.number if is_live else version.based_on
    await check_is_current(session, based_on)

    open_conflicts = [c for c in version.conflicts if not is_inside(c["where"], where)]
    if len(open_conflicts) < len(version.conflicts) and author.role is not Role.OWNER:
        raise NotAllowedError("Only an owner can choose between two sources.")

    changed = replace_value(version.rulebook, where, value)
    rules = Rulebook.model_validate(changed).model_dump(mode="json")

    # The old quotes no longer support this value. A person does.
    sources = [note for note in version.sources if not is_inside(note["where"], where)]
    if has_place(rules, where):  # not when an item was removed
        note = PersonNote(
            where=where, kind="person", user_id=author.id, name=author.full_name
        )
        sources.append(note.model_dump(mode="json"))

    draft = PolicyVersion(
        rulebook=rules,
        sources=sources,
        conflicts=open_conflicts,
        based_on=based_on,
        created_by=author.id,
    )
    session.add(draft)
    await session.commit()
    return draft


async def publish(session: AsyncSession, owner: User, draft: PolicyVersion) -> None:
    """Make this draft the version that agents use."""
    if owner.role is not Role.OWNER:
        raise NotAllowedError("Only an owner can publish rules.")

    # Let one publication happen at a time. Reading goes on as normal, so no
    # agent has to wait. PostgreSQL releases the lock when we commit.
    await session.execute(
        text("LOCK TABLE policy_versions IN SHARE ROW EXCLUSIVE MODE")
    )
    # Read the draft again: it may have changed while we waited for the lock.
    await session.refresh(draft)
    if draft.status is not VersionStatus.DRAFT:
        raise ConflictError("This version was already published.")
    # An open question is no problem if the rule itself is empty: agents then see
    # it as unknown. But a value that is in doubt may never go live.
    if any(is_known(draft.rulebook, c["where"]) for c in draft.conflicts):
        raise ConflictError("Two sources disagree. Choose the right value first.")
    await check_is_current(session, draft.based_on)

    published = await find_published_version(session)
    if published:
        published.status = VersionStatus.RETIRED
        # Send this change first, because only one row may be published.
        await session.flush()
    draft.status = VersionStatus.PUBLISHED
    draft.published_by = owner.id
    draft.published_at = func.now()
    await session.commit()
    logger.info("Rulebook version %s published by user %s", draft.number, owner.id)
