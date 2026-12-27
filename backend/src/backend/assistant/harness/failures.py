"""The error that tells the caller why an agent could not finish."""

from backend.business_setup.contract import AgentName
from backend.control.contract import FailureKind


class AgentFailedError(Exception):
    """The agent gave no usable answer. The details are in the logs."""

    def __init__(self, agent: AgentName, kind: FailureKind) -> None:
        super().__init__(f"{agent} could not finish: {kind}")
        self.agent = agent
        self.kind = kind
