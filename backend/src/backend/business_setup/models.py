"""Database tables for the rulebook versions and the owner's permissions."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum, ForeignKey, Identity, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class VersionStatus(StrEnum):
    DRAFT = "draft"  # prepared, but no agent can see it
    PUBLISHED = "published"  # the one version that agents use
    RETIRED = "retired"  # was published before


class PolicyVersion(Base):
    """One row is one complete rulebook. Its content never changes.

    A correction becomes a new row. So the owner approves exactly what they
    saw, and we can always look up what an agent knew on a certain day.
    """

    __tablename__ = "policy_versions"
    __table_args__ = (
        # PostgreSQL itself refuses a second published row.
        Index(
            "uq_policy_versions_one_published",
            "status",
            unique=True,
            postgresql_where=text("status = 'published'"),
        ),
    )

    # PostgreSQL counts: 1, 2, 3. A number may be skipped after a failed save.
    number: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    status: Mapped[VersionStatus] = mapped_column(
        Enum(
            VersionStatus,
            native_enum=False,
            length=30,
            values_callable=lambda statuses: [status.value for status in statuses],
        ),
        default=VersionStatus.DRAFT,
    )
    # The class Rulebook describes what is inside. JSONB is PostgreSQL's column
    # type for structured data.
    rulebook: Mapped[dict[str, Any]] = mapped_column(JSONB)

    # Lists of SourceNote and Conflict, see sources.py. Agents never read them.
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    conflicts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")

    # Which version was published when the work on this draft started. If another version
    # goes live in the meantime, this draft is out of date.
    based_on: Mapped[int | None] = mapped_column(ForeignKey("policy_versions.number"))

    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    published_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ActionPermission(Base):
    """One permission from the owner. Taking it back ends it, but keeps the row.

    So we can always see who allowed what, and from when until when.
    """

    __tablename__ = "action_permissions"
    __table_args__ = (
        # The same permission cannot be active twice. "nulls not distinct" makes
        # PostgreSQL treat two empty agents as equal. Normally it does not.
        Index(
            "uq_action_permissions_active",
            "action",
            "agent",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # Plain text, so an old row stays readable if we rename an action or agent.
    action: Mapped[str]
    agent: Mapped[str | None]  # None means every agent

    granted_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    revoked_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
