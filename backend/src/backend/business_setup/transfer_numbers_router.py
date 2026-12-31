"""API addresses to see and change who can take over a phone call."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend.business_setup.router import Editor, get_editor
from backend.business_setup.transfer_numbers import (
    TransferNumbers,
    choose_transfer_numbers,
    get_transfer_numbers,
)
from backend.platform.database import DatabaseSession

# Owners and administrators may look and choose.
router = APIRouter(
    prefix="/transfer-numbers",
    tags=["receptionist"],
    dependencies=[Depends(get_editor)],
)

# With the country in front, such as +12505550177. Twilio needs that.
PhoneNumber = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^\+[1-9]\d{7,14}$")
]


class TransferNumbersRequest(BaseModel):
    """Do not use a number that is forwarded to the receptionist. She would call herself."""

    model_config = ConfigDict(extra="forbid")

    office: PhoneNumber | None = None
    urgent: PhoneNumber | None = None


@router.get("")
async def show_numbers(session: DatabaseSession) -> TransferNumbers:
    return await get_transfer_numbers(session)


@router.put("")
async def change_numbers(
    numbers: TransferNumbersRequest, editor: Editor, session: DatabaseSession
) -> TransferNumbers:
    chosen = TransferNumbers(numbers.office, numbers.urgent)
    return await choose_transfer_numbers(session, editor, chosen)
