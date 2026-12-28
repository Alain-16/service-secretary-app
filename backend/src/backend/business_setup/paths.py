"""Finds one rule by its address, such as "services.drain_cleaning.price".

Items in a list are found by their id, not by their position. So an address
stays correct when the list gets another order.
"""

from typing import Any


def name_items(value: Any) -> Any:
    """Turn a list of services into {"drain_cleaning": {...}, ...}."""
    if isinstance(value, list) and value and isinstance(value[0], dict):
        if "id" in value[0]:
            return {item["id"]: item for item in value}
    return value


def is_inside(where: str, part: str) -> bool:
    """Is this address the part itself, or something in it?"""
    return where == part or where.startswith(part + ".")


def has_place(rules: Any, where: str) -> bool:
    """Does this address exist? Its value may still be unknown."""
    for name in where.split("."):
        rules = name_items(rules)
        if not isinstance(rules, dict) or name not in rules:
            return False
        rules = rules[name]
    return True


def is_known(rules: Any, where: str) -> bool:
    """Does this address exist, and does it have a value?"""
    for name in where.split("."):
        rules = name_items(rules)
        if not isinstance(rules, dict) or rules.get(name) is None:
            return False
        rules = rules[name]
    return True


def replace_value(rules: Any, where: str, value: Any) -> Any:
    """Return a copy of the rules with one value changed.

    A KeyError means that the address does not exist.
    """
    name, _, rest = where.partition(".")
    if isinstance(rules, list):
        return replace_item(rules, name, rest, value)
    if not isinstance(rules, dict) or name not in rules:
        raise KeyError(name)
    return {**rules, name: replace_value(rules[name], rest, value) if rest else value}


def replace_item(items: list[Any], name: str, rest: str, value: Any) -> list[Any]:
    """Change one item of a list. None removes it, and a new id adds one."""
    named = name_items(items) if items else {}
    is_new_item = not rest and value is not None
    if not isinstance(named, dict) or (name not in named and not is_new_item):
        raise KeyError(name)
    if rest:
        value = replace_value(named[name], rest, value)
    elif isinstance(value, dict):
        # The address decides the id, so the two can never disagree.
        value = {**value, "id": name}
    return [item for item in {**named, name: value}.values() if item is not None]
