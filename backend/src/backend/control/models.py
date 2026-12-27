"""Database tables: every action, its approval, and what needs a person."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.control.gateway.requests import ActionStatus
from backend.platform.database import Base
from backend.platform.identity.models import User


class ActionRecord(Base):
    __tablename__ = "actions"
    __table_args__ = (
        CheckConstraint("(staff_id IS NULL) <> (agent IS NULL)", name="one_actor"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(unique=True, nullable=False)

    staff_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    agent: Mapped[str | None]
    action: Mapped[str]
    target_id: Mapped[UUID | None]
    expected_version: Mapped[int | None]
    input: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    status: Mapped[ActionStatus] = mapped_column(
        Enum(
            ActionStatus,
            native_enum=False,
            length=50,
            values_callable=lambda statuses: [status.value for status in statuses],
        ),
        default=ActionStatus.RECEIVED,
    )
    reason: Mapped[str | None]
    result_ref: Mapped[str | None]
    rules_version: Mapped[int | None]
    grant_id: Mapped[UUID | None]

    correlation_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Only for actions that had to wait. selectin loads it together with the
    # action, because reading it later does not work in async code.
    approval: Mapped["ApprovalRequest | None"] = relationship(lazy="selectin")


class ApprovalAnswer(StrEnum):
    APPROVED = "approved"
    DECLINED = "declined"


class ApprovalRequest(Base):
    """The question to a person about one action, and the answer."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            "(answer IS NULL) = (decided_by IS NULL)"
            " AND (answer IS NULL) = (decided_at IS NULL)",
            name="complete_answer",
        ),
    )

    # The action's ID is also the ID here, so an action has one approval at most.
    action_id: Mapped[UUID] = mapped_column(ForeignKey("actions.id"), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # Empty until someone decides.
    answer: Mapped[ApprovalAnswer | None] = mapped_column(
        Enum(
            ApprovalAnswer,
            native_enum=False,
            length=30,
            values_callable=lambda answers: [answer.value for answer in answers],
        )
    )
    decided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None]


class ExceptionKind(StrEnum):
    """Why a person must look at it."""

    OUTCOME_UNKNOWN = "outcome_unknown"  # perhaps done, perhaps not
    APPROVAL_EXPIRED = "approval_expired"  # nobody decided in time
    NEVER_STARTED = "never_started"  # the system stopped before it began


class Resolution(StrEnum):
    RESOLVED = "resolved"
    DISMISSED = "dismissed"  # nothing had to be done


class ExceptionCase(Base):
    """One problem that the system cannot solve itself. A person closes it."""

    __tablename__ = "exception_cases"
    __table_args__ = (
        CheckConstraint(
            "(resolution IS NULL) = (closed_by IS NULL)"
            " AND (resolution IS NULL) = (closed_at IS NULL)"
            " AND (resolution IS NULL) = (note IS NULL)",
            name="complete_closing",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # unique: one problem never appears twice in the list.
    action_id: Mapped[UUID] = mapped_column(ForeignKey("actions.id"), unique=True)
    kind: Mapped[ExceptionKind] = mapped_column(
        Enum(
            ExceptionKind,
            native_enum=False,
            length=50,
            values_callable=lambda kinds: [kind.value for kind in kinds],
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Who said "I am working on this". Empty until someone does.
    taken_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Empty while it is open.
    resolution: Mapped[Resolution | None] = mapped_column(
        Enum(
            Resolution,
            native_enum=False,
            length=30,
            values_callable=lambda values: [value.value for value in values],
        )
    )
    note: Mapped[str | None]
    closed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    action: Mapped[ActionRecord] = relationship(lazy="selectin")
    taker: Mapped[User | None] = relationship(lazy="selectin", foreign_keys=[taken_by])
