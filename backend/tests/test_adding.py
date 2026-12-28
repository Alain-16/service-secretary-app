"""A second document adds to the live rules, and changes what it mentions."""

from typing import Any

from backend.business_setup.adding import add_rules
from backend.business_setup.proof import ProvenRules
from backend.business_setup.rulebook import Rulebook
from backend.business_setup.sources import Conflict, ImportedNote


def price(amount: str) -> dict:
    return {"type": "fixed", "amount": amount}


def service(id_: str, name: str, **more: Any) -> dict:
    return {"id": id_, "name": name, "offered": True} | more


def note(where: str, quote: str = "Old words") -> ImportedNote:
    return ImportedNote(where=where, kind="document", name="a.pdf", quote=quote)


def conflict(where: str, *values: str) -> Conflict:
    option = {"kind": "document", "name": "a.pdf", "quote": "Words"}
    return Conflict(where=where, options=[option | {"value": v} for v in values])


LIVE = {
    "profile": {"name": "Clean Inc.", "currency": "USD"},
    "locations": [
        {
            "id": "main",
            "city": "Chico",
            "hours": {"monday": [{"opens": "08:00", "closes": "18:00"}], "sunday": []},
            "closed_dates": ["2027-01-01"],
        }
    ],
    "zones": [{"id": "chico", "name": "Chico"}, {"id": "durham", "name": "Durham"}],
    "services": [
        service("deep", "Deep cleaning", price=price("280"), zone_ids=["chico"]),
        service("window", "Window washing"),
    ],
}


def dump(rules: dict) -> dict:
    return Rulebook.model_validate(rules).model_dump(mode="json")


def add(new: dict, notes: Any = (), conflicts: Any = (), live: Any = ((), ())):
    found = ProvenRules(dump(new), list(notes), list(conflicts))
    rules, *others = add_rules(dump(LIVE), list(live[0]), list(live[1]), found)
    return rules.model_dump(mode="json"), *others


def test_nothing_that_we_know_gets_lost() -> None:
    rules, _, _ = add({"fees": [{"id": "late", "name": "Late", "amount": "50"}]})
    assert rules["fees"][0]["amount"] == "50"
    for part, value in dump(LIVE).items():
        if part != "fees":
            assert rules[part] == value


def test_the_same_service_is_updated_and_not_doubled() -> None:
    old = [note("services.deep.price"), note("services.deep.name")]
    fresh = note("services.deep_cleaning.price", "New words")
    rules, notes, _ = add(
        {"services": [service("deep_cleaning", "DEEP cleaning", price=price("300"))]},
        [fresh],
        live=(old, ()),
    )
    assert [s["id"] for s in rules["services"]] == ["deep", "window"]
    deep = rules["services"][0]
    assert deep["price"] == price("300")
    assert deep["zone_ids"] == ["chico"]  # the new document did not say where
    # The new price has the new quote, and not the old one.
    quotes = [n.quote for n in notes if n.where == "services.deep.price"]
    assert quotes == ["New words"]


def test_something_else_with_the_same_id_is_new() -> None:
    rules, _, conflicts = add(
        {
            "zones": [{"id": "durham", "name": "Durham County"}],
            "services": [service("deep", "Deep freezer", zone_ids=["durham"])],
        },
        conflicts=[conflict("services.deep.price", "10", "20")],
    )
    freezer = rules["services"][-1]
    assert (freezer["id"], freezer["zone_ids"]) == ("deep_2", ["durham_2"])
    assert rules["services"][0]["price"] == price("280")
    assert [c.where for c in conflicts] == ["services.deep_2.price"]


def test_hours_and_holidays() -> None:
    new = {"id": "x", "city": "chico", "closed_dates": ["2027-07-04"]}
    hours = {"sunday": [{"opens": "10:00", "closes": "12:00"}]}
    rules, _, _ = add({"locations": [new | {"hours": hours}]})
    [location] = rules["locations"]
    assert location["closed_dates"] == ["2027-01-01", "2027-07-04"]
    assert location["hours"]["monday"][0]["opens"] == "08:00:00"
    assert location["hours"]["sunday"][0]["opens"] == "10:00:00"


def test_a_new_document_can_answer_an_open_question() -> None:
    question = conflict("services.window.price", "1", "2")
    window = service("w", "Window washing", price=price("90"))
    rules, _, conflicts = add({"services": [window]}, live=((), [question]))
    assert (rules["services"][1]["price"], conflicts) == (price("90"), [])
    # If the new document does not mention it, the question stays open.
    assert add({}, live=((), [question]))[2] == [question]


def test_doubt_about_a_live_rule() -> None:
    new = {"services": [service("deep", "Deep cleaning")]}
    # The new document contradicts itself, so agents may not use the rule.
    rules, notes, conflicts = add(
        new,
        conflicts=[conflict("services.deep.price", "280", "300")],
        live=([note("services.deep.price")], ()),
    )
    assert (rules["services"][0]["price"], notes, len(conflicts)) == (None, [], 1)
    # We only could not prove a new value. That says nothing about the live one.
    rules, _, conflicts = add(new, conflicts=[conflict("services.deep.price", "9")])
    assert (rules["services"][0]["price"], conflicts) == (price("280"), [])
