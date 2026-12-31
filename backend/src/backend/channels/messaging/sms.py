"""Sends one text message with Twilio."""

import asyncio

from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client

# Twilio refuses a longer text.
LONGEST_TEXT = 1600


class TextRefusedError(Exception):
    """Twilio said no, so nothing was sent. For example: the customer wrote STOP."""


class SmsSender:
    def __init__(self, twilio: Client, our_number: str) -> None:
        self.twilio = twilio
        self.our_number = our_number

    async def send(self, number: str, text: str) -> str:
        """Return Twilio's ID of the message. After another error, we do not know."""
        try:
            # This library waits for the answer, so we let it do that in another thread.
            message = await asyncio.to_thread(
                self.twilio.messages.create,
                to=number,
                from_=self.our_number,
                body=text[:LONGEST_TEXT],
            )
        except TwilioRestException as error:
            if 400 <= error.status < 500 and error.status != 429:
                raise TextRefusedError(f"Twilio error {error.code}") from error
            raise
        return message.sid
