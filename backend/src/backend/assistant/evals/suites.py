"""Every agent that may go live, with its examples (rule A4)."""

from backend.assistant.agents.receptionist.agent import RECEPTIONIST
from backend.assistant.evals.call_summary import CALL_SUMMARY_EXAMPLES
from backend.assistant.evals.document_reader import DOCUMENT_READER_EXAMPLES
from backend.assistant.evals.examples import AgentSuite
from backend.assistant.evals.picture_reader import PICTURE_READER_EXAMPLES
from backend.assistant.evals.receptionist import RECEPTIONIST_EXAMPLES
from backend.assistant.subagents.call_summary import CALL_SUMMARY
from backend.assistant.subagents.document_reader import DOCUMENT_READER
from backend.assistant.subagents.picture_reader import PICTURE_READER

# Add each new agent here. Its examples are in a file next to this one.
SUITES: tuple[AgentSuite, ...] = (
    AgentSuite(PICTURE_READER, PICTURE_READER_EXAMPLES),
    AgentSuite(DOCUMENT_READER, DOCUMENT_READER_EXAMPLES),
    AgentSuite(RECEPTIONIST, RECEPTIONIST_EXAMPLES),
    AgentSuite(CALL_SUMMARY, CALL_SUMMARY_EXAMPLES),
)
