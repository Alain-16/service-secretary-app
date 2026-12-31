"""How the receptionist sounds on the phone: a woman or a man, and with which name."""

from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.models import CharacterChoice
from backend.platform.identity.models import User


class Voice(StrEnum):
    WOMAN = "woman"
    MAN = "man"


# Used if nobody chose another name.
NAMES = {Voice.WOMAN: "Emma", Voice.MAN: "Dan"}


@dataclass(frozen=True)
class Character:
    voice: Voice
    name: str


async def get_character(session: AsyncSession) -> Character:
    """Return the newest choice. Before the first one, it is a woman called Emma."""
    choice = await session.scalar(
        select(CharacterChoice).order_by(CharacterChoice.id.desc()).limit(1)
    )
    if choice is None:
        return Character(Voice.WOMAN, NAMES[Voice.WOMAN])
    return Character(Voice(choice.voice), choice.name)


async def choose_character(
    session: AsyncSession, user: User, voice: Voice, name: str | None
) -> Character:
    """The next call uses it. A call that is busy keeps the voice it started with."""
    character = Character(voice, name or NAMES[voice])
    session.add(
        CharacterChoice(voice=character.voice, name=character.name, chosen_by=user.id)
    )
    await session.commit()
    return character
