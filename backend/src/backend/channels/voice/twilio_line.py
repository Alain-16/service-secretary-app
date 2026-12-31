"""One phone call at Twilio. It fits the description PhoneLine of the assistant."""

import asyncio
import json
from base64 import b64decode, b64encode
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketDisconnected
from twilio.http.http_client import TwilioHttpClient
from twilio.rest import Client
from twilio.rest.api.v2010.account.call import CallContext

from backend.channels.voice.phone_sound import FromPhone, ToPhone
from backend.platform.settings import Settings

# How long we wait for an answer when we ask Twilio to end or change a call.
SECONDS_FOR_TWILIO = 10


def create_twilio_client(settings: Settings) -> Client:
    return Client(
        settings.twilio_account_sid,
        settings.twilio_auth_token.get_secret_value(),
        http_client=TwilioHttpClient(timeout=SECONDS_FOR_TWILIO),
    )


class TwilioLine:
    def __init__(self, socket: WebSocket, stream_id: str, call: CallContext) -> None:
        self.socket = socket
        self.stream_id = stream_id
        self.call = call  # with this, we can change the call itself
        self.from_phone = FromPhone()
        self.to_phone = ToPhone()

    async def listen(self) -> AsyncIterator[bytes]:
        """Yield what the caller says. Twilio sends 50 small pieces per second."""
        # If the connection breaks, iter_text stops too. For us, that is hanging up.
        async for text in self.socket.iter_text():
            message = json.loads(text)
            if message["event"] == "stop":
                return
            if message["event"] == "media":
                sound = b64decode(message["media"]["payload"])
                yield self.from_phone.convert(sound)

    async def play(self, sound: bytes) -> None:
        payload = b64encode(self.to_phone.convert(sound)).decode()
        await self.send({"event": "media", "media": {"payload": payload}})

    async def stop_playing(self) -> None:
        await self.send({"event": "clear"})

    async def hang_up(self) -> None:
        # Closing our connection is not enough: then Twilio would say that we have a
        # technical problem. This library waits for the answer of Twilio, so we let it
        # do that in another thread, and our other calls go on.
        await asyncio.to_thread(self.call.update, status="completed")

    async def send(self, message: dict[str, Any]) -> None:
        # The caller may hang up while the receptionist speaks. That is no mistake.
        with suppress(WebSocketDisconnect, WebSocketDisconnected):
            await self.socket.send_json({**message, "streamSid": self.stream_id})
