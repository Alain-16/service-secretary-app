"""Every agent that may go live, with its examples (rule A4)."""

from backend.assistant.evals.examples import AgentSuite

# Add each new agent here. Its examples are in a file next to this one, such as
# document_reader.py. It is empty until we build the first agent.
SUITES: tuple[AgentSuite, ...] = ()
