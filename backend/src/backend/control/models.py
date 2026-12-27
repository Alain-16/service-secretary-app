"""Database tables: every action and agent run, and what needs a person."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    func,
    text,
)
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
    # The agents that asked this agent for help, the first one first.
    asked_by: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'")
    )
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
    AGENT_FAILED = "agent_failed"  # an agent could not finish its work


class FailureKind(StrEnum):
    """Why an agent could not finish."""

    SWITCHED_OFF = "switched_off"  # a person stopped this agent
    LIMIT_REACHED = "limit_reached"  # too many steps, too slow or too expensive
    MODEL_UNAVAILABLE = "model_unavailable"  # OpenAI did not answer, twice
    BAD_ANSWER = "bad_answer"  # the model kept making mistakes
    BROKEN = "broken"  # a mistake in our own code, or in a tool
    INTERRUPTED = "interrupted"  # the system stopped in the middle of it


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
        # A case is about one action, or about one problem of one agent.
        CheckConstraint(
            "(action_id IS NULL) = (kind = 'agent_failed')"
            " AND (action_id IS NULL) = (agent IS NOT NULL)"
            " AND (action_id IS NULL) = (failure IS NOT NULL)",
            name="one_subject",
        ),
        # While a case is open, the same problem of the same agent joins it.
        Index(
            "one_open_case",
            "agent",
            "failure",
            unique=True,
            postgresql_where=text("resolution IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # unique: one problem never appears twice in the list.
    action_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("actions.id"), unique=True
    )
    # Only for agent_failed. The runs point to this case.
    agent: Mapped[str | None]
    failure: Mapped[FailureKind | None] = mapped_column(
        Enum(
            FailureKind,
            native_enum=False,
            length=50,
            values_callable=lambda kinds: [kind.value for kind in kinds],
        )
    )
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

    action: Mapped[ActionRecord | None] = relationship(lazy="selectin")
    taker: Mapped[User | None] = relationship(lazy="selectin", foreign_keys=[taken_by])


class AgentStop(Base):
    """A person switched off one agent, or all of them. Rows are never deleted."""

    __tablename__ = "agent_stops"
    __table_args__ = (
        CheckConstraint(
            "(restarted_by IS NULL) = (restarted_at IS NULL)", name="complete_restart"
        ),
        # One active stop for each agent. PostgreSQL normally sees two empty values
        # as different, but here an empty agent means "all", so they are the same.
        Index(
            "one_active_stop",
            "agent",
            unique=True,
            postgresql_where=text("restarted_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent: Mapped[str | None]  # empty means every agent
    note: Mapped[str]
    stopped_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    stopped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Empty while it is stopped.
    restarted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    restarted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunStatus(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"
    RESTARTED = "restarted"  # interrupted, and then done again in a new run


class AgentRun(Base):
    """One time that an agent worked. It never contains customers' details."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "(status = 'running') = (finished_at IS NULL)"
            " AND (status = 'failed') = (failure IS NOT NULL)"
            " AND (status = 'failed') = (case_id IS NOT NULL)",
            name="complete_result",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent: Mapped[str]
    version: Mapped[str]
    # The call, click or event that started it. Its actions have the same one.
    correlation_id: Mapped[UUID]
    # The run of the agent that asked for this. Empty if no agent did.
    parent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("agent_runs.id"), index=True
    )
    # One piece of work. It stays the same if the work is done again after a crash.
    work_id: Mapped[str] = mapped_column(index=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    # If it is still running after this, the system stopped in the middle of it.
    must_end_by: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[RunStatus] = mapped_column(
        Enum(
            RunStatus,
            native_enum=False,
            length=30,
            values_callable=lambda values: [value.value for value in values],
        ),
        default=RunStatus.RUNNING,
    )
    failure: Mapped[FailureKind | None] = mapped_column(
        Enum(
            FailureKind,
            native_enum=False,
            length=50,
            values_callable=lambda kinds: [kind.value for kind in kinds],
        )
    )
    case_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("exception_cases.id"), index=True
    )

    models: Mapped[list[str]] = mapped_column(JSONB, default=list)
    steps: Mapped[int] = mapped_column(default=0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    # The highest possible cost, until we know the real one.
    dollars: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    # For each call: the tool's name, how it ended, and how long it took.
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
