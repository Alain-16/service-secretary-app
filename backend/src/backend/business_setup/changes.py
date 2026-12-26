"""Compares two rulebooks, so the owner reads only what is different."""

from typing import Any

from pydantic import BaseModel

from backend.business_setup.paths import name_items
from backend.business_setup.rulebook import Rulebook


class Change(BaseModel):
    """before is None when something was added, after when it was removed."""

    where: str  # for example "services.drain_cleaning.price.amount"
    before: Any
    after: Any


def find_changes(before: Rulebook | None, after: Rulebook) -> list[Change]:
    """List every difference. Without a rulebook before, everything is new."""
    old = before.model_dump(mode="json") if before else {}
    return compare("", old, after.model_dump(mode="json"))


def compare(where: str, before: Any, after: Any) -> list[Change]:
    before, after = name_items(before), name_items(after)
    if before == after:
        return []
    if not (isinstance(before, dict) and isinstance(after, dict)):
        return [Change(where=where, before=before, after=after)]

    # Look inside both, and add the name of each part to the path.
    changes = []
    for name in [*before, *(name for name in after if name not in before)]:
        path = f"{where}.{name}" if where else name
        changes += compare(path, before.get(name), after.get(name))
    return changes
