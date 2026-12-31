"""What every request from Twilio needs: proof that it is really from Twilio."""

from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, Response, status
from twilio.request_validator import RequestValidator

from backend.platform.settings import Settings


async def get_our_address(request: Request) -> str:
    settings: Settings = request.app.state.settings
    return settings.voice_url.rstrip("/")


OurAddress = Annotated[str, Depends(get_our_address)]


async def read_signed_form(
    request: Request,
    our_address: OurAddress,
    x_twilio_signature: Annotated[str, Header()] = "",
) -> dict[str, str]:
    """Return what Twilio sent, or refuse the request if it is not from Twilio."""
    form = dict(await request.form())
    settings: Settings = request.app.state.settings
    # Twilio signs every request with a secret that only Twilio and we know.
    validator = RequestValidator(settings.twilio_auth_token.get_secret_value())
    if not validator.validate(our_address + request.url.path, form, x_twilio_signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not signed by Twilio")
    return form


SignedForm = Annotated[dict[str, str], Depends(read_signed_form)]


def answer_twilio(instructions: str) -> Response:
    return Response(instructions, media_type="application/xml")
