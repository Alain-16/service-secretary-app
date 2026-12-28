"""Where each rule came from, and where two sources disagree."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from backend.business_setup.paths import has_place, is_inside, name_items
from backend.business_setup.rulebook import LongText, Rulebook, RulebookPart, ShortText

# The address of a rule, for example "fees.call_out.amount". It needs at least
# two names. Otherwise one note on "services" could claim to prove every service.
RuleAddress = Annotated[
    str, Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)+$", max_length=300)
]


class ImportedSource(RulebookPart):
    """A document, or a tool of the client such as a spreadsheet."""

    kind: Literal["document", "tool"]
    name: ShortText  # "rulebook.pdf"
    place: ShortText | None = None  # "page 4", or "Prices!B4"
    # The exact words, so the owner can check the rule without searching.
    quote: LongText


class ImportedNote(ImportedSource):
    where: RuleAddress


class PersonNote(RulebookPart):
    """A person chose this value. Our code fills this in from their login."""

    where: RuleAddress
    kind: Literal["person"]
    user_id: UUID
    name: str


SourceNote = Annotated[ImportedNote | PersonNote, Field(discriminator="kind")]


class ConflictOption(ImportedSource):
    value: Any


class Conflict(RulebookPart):
    """One rule that the owner must settle.

    With two or more options, the sources disagree. With one option, we found a
    value but could not prove it.
    """

    where: RuleAddress
    options: Annotated[list[ConflictOption], Field(min_length=1)]


def find_unknown_places(
    rulebook: Rulebook, notes: list[ImportedNote], conflicts: list[Conflict]
) -> list[str]:
    """List the addresses that do not exist in this rulebook."""
    rules = rulebook.model_dump(mode="json")
    places = [item.where for item in [*notes, *conflicts]]
    return [where for where in places if not has_place(rules, where)]


def find_sources(where: str, notes: list[SourceNote]) -> list[SourceNote]:
    """Return the notes about this rule, or about the part that it is in.

    The most exact notes win. If a person corrected only the price, we show
    that, and not the old quote about the whole service.
    """
    exact = [note for note in notes if is_inside(note.where, where)]
    if exact:
        return exact
    around = [note for note in notes if is_inside(where, note.where)]
    longest = max((len(note.where) for note in around), default=0)
    return [note for note in around if len(note.where) == longest]


def find_rules_without_source(rulebook: Rulebook, notes: list[SourceNote]) -> list[str]:
    """List every known rule that no source supports."""
    return [
        where
        for where in list_known_rules(rulebook.model_dump(mode="json"))
        if not any(is_inside(where, note.where) for note in notes)
    ]


def list_known_rules(value: Any, where: str = "") -> list[str]:
    value = name_items(value)
    # A price is one rule, although it has a type and an amount.
    if not isinstance(value, dict) or "type" in value:
        # Without a dot it is an empty list, such as "fees": it says nothing.
        return [where] if value is not None and "." in where else []

    rules = []
    for name, inside in value.items():
        if name != "id":  # our own name for it, not a rule
            rules += list_known_rules(inside, f"{where}.{name}" if where else name)
    return rules
