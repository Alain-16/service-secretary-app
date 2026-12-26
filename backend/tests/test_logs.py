"""Logs must be useful, and must not contain private data."""

import logging

import pytest
from httpx2 import AsyncClient

from backend.platform.logs import SafeFormatter, hide_private_data

PRIVATE = [
    "token=9xLmgWfPqJl2-PqNXa8k",
    'set {"password": "correct-horse"}',
    "login_token=abc123; Path=/",
    "Authorization: Bearer abc123",
    "GET /auth/google/callback?state=abc123&code=4/0AbCd",
    "postgresql+psycopg://secretary:hunter22@localhost:5433/secretary",
    "$argon2id$v=19$m=65536,t=3,p=4$abc$def",
    "Key (email)=(ana@example.com) already exists",
    "call 250-555-0101 now",
    "call +1 (250) 555 0101",
    "card 4111 1111 1111 1111",
]
SECRETS = "9xLm horse abc123 0AbCd hunter22 argon2 ana@ 555 4111".split()

HARMLESS = [
    "event 0860740d-1234-4567-8901-250555010112 handled in 12 ms",
    "GET /staff -> 200 in 8 ms",
    "2026-12-25 10:30:15,123 INFO status code: 200, 3 attempts",
    "http://localhost:8000/health",
]


@pytest.mark.parametrize("text", PRIVATE)
def test_private_data_is_hidden(text: str) -> None:
    hidden = hide_private_data(text)
    assert not [secret for secret in SECRETS if secret in hidden], hidden


@pytest.mark.parametrize("text", HARMLESS)
def test_useful_text_stays(text: str) -> None:
    assert hide_private_data(text) == text


def test_error_details_are_cleaned_too() -> None:
    try:
        raise ValueError("no user ana@example.com")
    except ValueError as error:
        details = (type(error), error, error.__traceback__)
    record = logging.LogRecord("x", logging.ERROR, "", 0, "Failed", None, details)
    text = SafeFormatter("%(message)s").format(record)
    assert "ValueError: no user [email]" in text


@pytest.mark.anyio
async def test_each_request_has_its_own_id_in_answer_and_log(
    visitor: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    logging.getLogger().addHandler(caplog.handler)
    caplog.handler.setFormatter(SafeFormatter("[%(correlation_id)s] %(message)s"))
    first = await visitor.get("/auth/me?token=very-secret")
    second = await visitor.get("/auth/me")
    logging.getLogger().removeHandler(caplog.handler)

    first_id = first.headers["X-Request-ID"]
    assert first_id != second.headers["X-Request-ID"]
    assert f"[{first_id}] GET /auth/me -> 401" in caplog.text
    assert "very-secret" not in caplog.text
