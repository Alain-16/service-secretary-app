"""Gives every API request an ID, and logs what happened to it."""

import logging
from time import perf_counter
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.platform.logs import correlation_id

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"


class RequestLog:
    """A middleware: code that wraps around every request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The app also receives other signals here, such as "starting up".
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4()
        correlation_id.set(request_id)
        started_at = perf_counter()
        status = 500  # Stays 500 if the app crashes before it answers.

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                # With this ID from the answer, we can find the request's logs.
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = str(request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            # A healthy /health is asked for every few seconds. Skip those.
            if not (scope["path"] == "/health" and status == 200):
                milliseconds = (perf_counter() - started_at) * 1000
                # scope["path"] is the address without the part after "?".
                logger.info(
                    "%s %s -> %d in %.0f ms",
                    scope["method"],
                    scope["path"],
                    status,
                    milliseconds,
                )
