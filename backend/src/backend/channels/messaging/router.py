"""The address that Twilio uses when a customer sends a text message."""

from fastapi import APIRouter, Response

from backend.channels.messaging.receiving import receive_text
from backend.channels.twilio_requests import SignedForm, answer_twilio
from backend.platform.database import DatabaseSession

NO_ANSWER_YET = "<Response/>"

router = APIRouter()


@router.post("/texts/incoming")
async def welcome_text(form: SignedForm, session: DatabaseSession) -> Response:
    """Only save it. Twilio does not wait long enough for an answer of the AI."""
    await receive_text(
        session,
        twilio_id=form["MessageSid"],
        sender=form.get("From", ""),
        text=form.get("Body", ""),
        has_picture=form.get("NumMedia", "0") != "0",
    )
    return answer_twilio(NO_ANSWER_YET)
