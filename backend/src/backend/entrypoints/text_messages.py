"""Connects text messages with Twilio. The API and the worker both use this."""

from backend.business_setup.contract import Action
from backend.channels.messaging.confirmation import VisitConfirmer
from backend.channels.messaging.sms import SmsSender
from backend.channels.voice.twilio_line import create_twilio_client
from backend.control.gateway.definitions import REGISTERED_ACTIONS
from backend.platform.settings import Settings


def register_texting(settings: Settings) -> SmsSender | None:
    """From now on, this process can confirm visits. None: we send no text messages."""
    needed = (
        settings.twilio_account_sid,
        settings.twilio_auth_token,
        settings.twilio_phone_number,
    )
    if None in needed:
        return None
    sender = SmsSender(create_twilio_client(settings), settings.twilio_phone_number)
    REGISTERED_ACTIONS[Action.SEND_CONFIRMATION] = VisitConfirmer(
        sender
    ).create_action()
    return sender
