"""API addresses to see and change how the receptionist sounds on the phone."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend.business_setup.characters import (
    Character,
    Voice,
    choose_character,
    get_character,
)
from backend.business_setup.router import Editor, get_editor
from backend.platform.database import DatabaseSession

# Owners and administrators may look and choose.
router = APIRouter(
    prefix="/receptionist-character",
    tags=["receptionist"],
    dependencies=[Depends(get_editor)],
)


class CharacterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    voice: Voice
    # Only letters, spaces, - and '. The name goes into the AI's instructions, so
    # it must not be able to contain an instruction.
    name: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                pattern=r"^[^\W\d_]+(?:[ '-][^\W\d_]+)?$",
                max_length=30,
            ),
        ]
        | None
    ) = None


@router.get("")
async def show_character(session: DatabaseSession) -> Character:
    return await get_character(session)


@router.put("")
async def change_character(
    choice: CharacterRequest, editor: Editor, session: DatabaseSession
) -> Character:
    return await choose_character(session, editor, choice.voice, choice.name)
