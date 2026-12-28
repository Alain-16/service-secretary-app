"""Adds the rules of a new document to the rules that are live now.

What the new document says wins, because it is the owner's latest word. What it does
not mention stays as it was.
"""

from typing import Any

from backend.business_setup.paths import is_inside, is_known, name_items, replace_value
from backend.business_setup.proof import ProvenRules
from backend.business_setup.quotes import words_in
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.sources import Conflict, SourceNote, list_known_rules

# How we recognise the same thing in two documents. An id is not enough: an agent
# makes it up, and it can be a bit different the next time.
TITLES = {
    "locations": "city",
    "zones": "name",
    "services": "name",
    "fees": "name",
    "approved_answers": "question",
}


def add_rules(
    live: dict[str, Any],
    live_notes: list[SourceNote],
    live_conflicts: list[Conflict],
    new: ProvenRules,
) -> tuple[Rulebook, list[SourceNote], list[Conflict]]:
    """Return the live rules together with the new ones."""
    new_ids = find_ids(live, new.rulebook)
    added = use_ids(new.rulebook, new_ids)
    rules = combine(live, added)

    changed = list_known_rules(added)
    notes = [
        note
        for note in live_notes
        # An old quote no longer supports a rule that the new document changed.
        if not any(is_inside(note.where, where) for where in changed)
    ] + [change_place(note, new_ids) for note in new.notes]
    conflicts = [c for c in live_conflicts if not is_known(added, c.where)]

    for conflict in (change_place(c, new_ids) for c in new.conflicts):
        if len(conflict.options) > 1:
            # The new document contradicts itself, so this rule is in doubt now.
            rules = replace_value(rules, conflict.where, None)
            notes = [n for n in notes if not is_inside(n.where, conflict.where)]
        elif is_known(rules, conflict.where):
            continue  # we only could not prove it, so the live rule stays
        conflicts = [c for c in conflicts if c.where != conflict.where]
        conflicts.append(conflict)
    return Rulebook.model_validate(rules), notes, conflicts


def find_ids(live: dict[str, Any], new: dict[str, Any]) -> dict[tuple[str, str], str]:
    """Decide which id each new item gets: the one of the same live item, if any."""
    result = {}
    for part, title in TITLES.items():
        by_title = {simplify(item[title]): item["id"] for item in live[part]}
        used = {item["id"] for item in live[part]}
        for item in new[part]:
            id_ = by_title.get(simplify(item[title]))
            if id_ is None:
                # Something new. It may not take the id of something else.
                id_, number = item["id"], 2
                while id_ in used:
                    id_, number = f"{item['id'][:55]}_{number}", number + 1
            used.add(id_)
            result[part, item["id"]] = id_
    return result


def simplify(title: str) -> tuple[str, ...]:
    """Make "Deep Cleaning" and "deep cleaning:" the same."""
    return tuple(words_in(title))


def use_ids(rules: dict[str, Any], ids: dict[tuple[str, str], str]) -> dict[str, Any]:
    changed = dict(rules)
    for part in TITLES:
        changed[part] = [{**item, "id": ids[part, item["id"]]} for item in rules[part]]
    for service in changed["services"]:
        if service["zone_ids"] is not None:
            service["zone_ids"] = [ids["zones", zone] for zone in service["zone_ids"]]
    return changed


def change_place(item: Any, ids: dict[tuple[str, str], str]) -> Any:
    """Give a note or a conflict the address with the new id."""
    part, name, *rest = item.where.split(".")
    new_name = ids.get((part, name), name)
    return item.model_copy(update={"where": ".".join([part, new_name, *rest])})


def combine(old: Any, new: Any) -> Any:
    """Put two values together. An unknown new value changes nothing."""
    if new is None:
        return old
    if is_list_of_items(old) or is_list_of_items(new):
        items = dict(name_items(old) or {})
        for id_, item in name_items(new).items() if new else ():
            items[id_] = combine(items.get(id_), item)
        return list(items.values())
    # A price is one rule, although it has a type and an amount.
    if isinstance(old, dict) and isinstance(new, dict) and "type" not in new:
        return {
            name: join_dates(old.get(name), value)
            if name == "closed_dates"
            else combine(old.get(name), value)
            for name, value in new.items()
        }
    return new


def is_list_of_items(value: Any) -> bool:
    return (
        isinstance(value, list) and bool(value) and isinstance(name_items(value), dict)
    )


def join_dates(old: list[str] | None, new: list[str] | None) -> list[str] | None:
    """A new holiday does not open the company on the holidays that we know."""
    if old is None or new is None:
        return old if new is None else new
    return sorted({*old, *new})
