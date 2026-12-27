from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backend.business_setup.contract import AgentName
from backend.platform.identity.models import Role, User


@dataclass(frozen=True)
class StaffActor:
    user_id: UUID
    role: Role
    is_approver: bool = False

    @classmethod
    def from_user(cls, user: User) -> "StaffActor":
        return cls(user.id, user.role, user.is_approver)


@dataclass(frozen=True)
class AgentActor:
    """An agent, and the agents that asked for its help, the first one first."""

    agent: AgentName
    asked_by: tuple[AgentName, ...] = ()

    @property
    def chain(self) -> tuple[AgentName, ...]:
        return (*self.asked_by, self.agent)


Actor = StaffActor | AgentActor


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=200)

    action: str = Field(min_length=1, max_length=100)

    target_id: UUID | None = None

    expected_version: int | None = None

    input: dict[str, JsonValue] = {}


class ActionStatus(StrEnum):
    RECEIVED = "received"  # saved, but nothing was done yet
    NEEDS_APPROVAL = "needs_approval"  # waits for a person
    RUNNING = "running"  # being done at this moment
    CONFIRMED = "confirmed"  # done, for certain
    REJECTED = "rejected"  # a check said no
    FAILED = "failed"  # not done, for certain
    DECLINED = "declined"  # a person said no
    EXPIRED = "expired"  # nobody decided in time
    OUTCOME_UNKNOWN = "outcome_unknown"


class ActionResult(BaseModel):
    action_id: UUID
    status: ActionStatus
    reason: str | None = None
    result_ref: str | None = None
    replayed: bool = False
