"""Sets up the logs: one clear line per message, without private data."""

import logging
import re
from contextvars import ContextVar
from uuid import UUID, uuid4

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(correlation_id)s] %(message)s"

# The ID of the call, click or event we are busy with. A ContextVar is a variable
# that has its own value for each task, so two requests that run at the same
# moment do not mix up their IDs.
correlation_id: ContextVar[UUID | None] = ContextVar("correlation_id", default=None)

# What must never be readable in a log, and what we write instead. This is a
# safety net. The first rule stays: log IDs, not names, numbers or messages.
PRIVATE_PATTERNS = [
    # Passwords, tokens and keys, such as "token=abc" or "password": "abc".
    (
        re.compile(
            r"""(\w*(?:password|passwd|secret|token|api_?key|authorization)\w*["']?"""
            r"""\s*[=:]\s*["']?(?:bearer\s+)?)[^\s"'&,;}]+""",
            re.IGNORECASE,
        ),
        r"\1[hidden]",
    ),
    # The one-time code in the address when Google sends someone back to us.
    (re.compile(r"([?&](?:code|state)=)[^\s\"'&]+"), r"\1[hidden]"),
    # The password in a database address: driver://user:password@host
    (re.compile(r"(://[^\s:/@]+:)[^\s@]+@"), r"\1[hidden]@"),
    (re.compile(r"\$argon2\S+"), "[hidden]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    # Bank card numbers: 13 to 19 digits, with or without spaces between them.
    (re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])"), "[card]"),
    # Phone numbers, such as +1 250-555-0101 or (250) 555 0101.
    (
        re.compile(
            r"(?<![\w-])(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?![\w-])"
        ),
        "[phone]",
    ),
]


def hide_private_data(text: str) -> str:
    for pattern, replacement in PRIVATE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def current_correlation_id() -> UUID:
    """Return the ID of the current work, and start a new one if needed."""
    current = correlation_id.get()
    if current is None:
        current = uuid4()
        correlation_id.set(current)
    return current


class SafeFormatter(logging.Formatter):
    """Adds the correlation ID and hides private data in the finished text."""

    def format(self, record: logging.LogRecord) -> str:
        record.correlation_id = correlation_id.get() or "-"
        # super().format() also adds the details of an error, so those are
        # cleaned here as well.
        return hide_private_data(super().format(record))


def configure_logging() -> None:
    """Send every log message through our formatter. Call it once per process."""
    handler = logging.StreamHandler()
    handler.setFormatter(SafeFormatter(LOG_FORMAT))
    # force=True replaces the settings that another library made before us.
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)

    # uvicorn, the web server, brings its own log settings. Remove them, so its
    # messages go through our formatter too.
    for name in ("uvicorn", "uvicorn.error"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True

    # uvicorn's list of requests shows full addresses, including secret codes.
    # request_log.py writes a safe line instead.
    logging.getLogger("uvicorn.access").disabled = True
