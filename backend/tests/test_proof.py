"""Only what is really in the document may go live (rule B5)."""

from datetime import time
from typing import Any

import pytest

from backend.business_setup.proof import FoundRules, Page, ProvenRules, keep_proven
from backend.business_setup.quotes import contains, proves, times_in

PAGES = [
    Page("Clean Inc.\nChico, California\nCall 222 555 7777"),
    Page(
        "Deep cleaning 280 dollars per visit\nHome cleaning 45 dollars\nper hour\n"
        "Late cancellation 50 dollars\nWe do not remove mold."
    ),
    Page("Oven cleaning 35 dollars", is_picture=True),
    Page(None, is_picture=True),
]


# --- One quote ----------------------------------------------------------------


def test_a_quote_must_really_be_on_the_page() -> None:
    text = "Home cleaning:  45 dollars\nper hour"
    assert contains(text, "home cleaning 45 dollars per hour")
    assert not contains(text, "home cleaning per hour")  # something is left out
    assert not contains(text, "home cleaning 4")  # only a part of a number
    assert not contains(text, "...")


PRICE = "services.x.price"
FIXED = {"type": "fixed", "amount": "280.00"}
HOURLY = {"type": "hourly", "amount": "52.50"}
MONDAY = "locations.x.hours.monday"
OPEN = [{"opens": "08:00:00", "closes": "18:00:00"}]


@pytest.mark.parametrize(
    ("quote", "where", "value", "name", "is_proven"),
    [
        ("Deep cleaning 280 dollars", PRICE, FIXED, "Deep cleaning", True),
        ("Deep cleaning 1,280 dollars", PRICE, FIXED, "Deep cleaning", False),
        ("Deep cleaning 28 dollars", PRICE, FIXED, "Deep cleaning", False),
        # The price of another service, or per hour instead of per visit.
        ("Home cleaning 280 dollars", PRICE, FIXED, "Deep cleaning", False),
        ("Deep cleaning 280 dollars per hour", PRICE, FIXED, "Deep cleaning", False),
        ("Office 52.50 per hour", PRICE, HOURLY, "Office", True),
        ("Office 52.50", PRICE, HOURLY, "Office", False),
        ("Late fee 50 dollars", "fees.x.amount", "50.00", "Late fee", True),
        ("We do not remove mold", "services.x.offered", False, "Mold removal", True),
        (
            "We never clean up biohazards",
            "services.x.offered",
            False,
            "Biohazard cleanup",
            True,
        ),
        ("We clean ovens", "services.x.offered", True, "Mold removal", False),
        ("Monday 8 AM to 6 PM", MONDAY, OPEN, None, True),
        ("Monday 8:00 a.m. - 6:00 p.m.", MONDAY, OPEN, None, True),
        ("Monday 08:00-18:00", MONDAY, OPEN, None, True),
        ("Monday 8 AM to 5 PM", MONDAY, OPEN, None, False),
        ("Closed on Monday", MONDAY, [], None, True),
        ("Open Tuesday to Friday", MONDAY, [], None, False),
        ("1 January 2027", "locations.x.closed_dates", ["2027-01-01"], None, True),
        ("January 1st, 2027", "locations.x.closed_dates", ["2027-01-01"], None, True),
        ("1 January", "locations.x.closed_dates", ["2027-01-01"], None, False),
        ("Call (222) 555-7777", "profile.phone", "222 555 7777", None, True),
        ("Call 222 555 7778", "profile.phone", "222 555 7777", None, False),
        ("Chico, California", "locations.x.city", "Chico", None, True),
        ("Chico, California", "locations.x.city", "Durham", None, False),
        ("You pay 40 dollars.", "approved_answers.x.answer", "You pay 40", None, True),
        ("You pay 40 dollars.", "approved_answers.x.answer", "It is free", None, False),
    ],
)
def test_what_a_quote_proves(
    quote: str, where: str, value: Any, name: str | None, is_proven: bool
) -> None:
    assert proves(quote, where, value, name) is is_proven


def test_finding_times() -> None:
    assert times_in("noon to midnight") == {time(12), time(0)}
    assert times_in("12 AM, 12 PM, 12:30 pm") == {time(0), time(12), time(12, 30)}
    assert times_in("45 dollars, page 8, 25:00") == set()


# --- A whole document ---------------------------------------------------------


def service(id_: str, name: str, amount: str | None = None, **more: Any) -> dict:
    price = {"type": "fixed", "amount": amount} if amount else None
    return {"id": id_, "name": name, "offered": True, "price": price} | more


def source(where: str, page: int, quote: str) -> dict:
    return {"where": where, "page": page, "quote": quote}


def check(rulebook: dict, sources: list[dict], conflicts: Any = ()) -> ProvenRules:
    found = FoundRules.model_validate(
        {"rulebook": rulebook, "sources": sources, "conflicts": list(conflicts)}
    )
    return keep_proven(found, PAGES, "manual.pdf")


def test_a_proven_rule_keeps_its_page_and_quote() -> None:
    quote = "Home cleaning 45 dollars\nper hour"
    price = {"type": "hourly", "amount": "45"}
    result = check(
        {"services": [service("home", "Home cleaning") | {"price": price}]},
        [source("services.home", 2, quote)],
    )
    assert result.rulebook["services"][0]["price"]["amount"] == "45"
    assert (result.conflicts, result.left_out) == ([], [])
    note = next(n for n in result.notes if n.where == "services.home.price")
    assert (note.name, note.place) == ("manual.pdf", "page 2")
    assert note.quote == "Home cleaning 45 dollars per hour"  # one line again


@pytest.mark.parametrize(
    ("page", "quote", "is_shown"),
    [
        (2, "Deep cleaning 280 dollars per visit", True),  # the agent wrote 28
        (2, "Deep cleaning 28 dollars per visit", False),  # an invented quote
        (99, "Deep cleaning 28 dollars per visit", False),  # an invented page
    ],
)
def test_a_wrong_price_never_goes_live(page: int, quote: str, is_shown: bool) -> None:
    name = "Deep cleaning 280 dollars"
    result = check(
        {"services": [service("deep", "Deep cleaning", "28")]},
        [
            source("services.deep.name", 2, name),
            source("services.deep.offered", 2, name),
            source("services.deep.price", page, quote),
        ],
    )
    assert result.rulebook["services"][0]["price"] is None
    # The owner sees what we found, but never a quote that does not exist.
    assert [c.where for c in result.conflicts] == ["services.deep.price"] * is_shown


def test_rules_from_pictures_are_marked() -> None:
    result = check(
        {"services": [service("oven", "Oven cleaning", "35")]},
        [source("services.oven", 3, "Oven cleaning 35 dollars")],
    )
    assert {note.place for note in result.notes} == {"page 3 (picture)"}


def test_a_page_that_nobody_could_read_proves_nothing() -> None:
    result = check(
        {"services": [service("sofa", "Sofa cleaning", "85")]},
        [source("services.sofa", 4, "Sofa cleaning 85 dollars")],
    )
    assert result.left_out == ["services: Sofa cleaning"]


def test_a_conflict_is_a_question_and_the_rest_stays() -> None:
    fee = {"id": "late", "name": "Late cancellation", "amount": "50"}
    options = [
        {"value": "50", "page": 2, "quote": "Late cancellation 50 dollars"},
        {
            "value": "40",
            "page": 2,
            "quote": "Late cancellation 40 dollars",
        },  # not there
    ]
    result = check(
        {"fees": [fee]},
        [source("fees.late", 2, "Late cancellation 50 dollars")],
        [
            {"where": "fees.late.amount", "options": options},
            {"where": "fees.nothing.amount", "options": options},
        ],
    )
    # Even if the agent chose a value itself, it is empty now.
    assert result.rulebook["fees"][0]["amount"] is None
    [conflict] = result.conflicts
    assert [option.value for option in conflict.options] == ["50"]


def test_a_question_is_not_lost_without_another_source() -> None:
    """A real model gave only the quotes of the conflict, and nothing else."""
    quote = "Late cancellation 50 dollars"
    options = [{"value": value, "page": 2, "quote": quote} for value in ("50", "40")]
    result = check(
        {"fees": [{"id": "late", "name": "Late cancellation"}]},
        [],
        [{"where": "fees.late.amount", "options": options}],
    )
    assert result.left_out == []
    assert [c.where for c in result.conflicts] == ["fees.late.amount"]


def test_an_unproven_zone_does_not_break_the_services() -> None:
    result = check(
        {
            "zones": [{"id": "chico", "name": "Chico"}, {"id": "mars", "name": "Mars"}],
            "services": [service("deep", "Deep cleaning", zone_ids=["chico", "mars"])],
        },
        [
            source("zones.chico", 1, "Chico, California"),
            source("zones.mars", 1, "Chico, California"),
            source("services.deep", 2, "Deep cleaning 280 dollars per visit"),
        ],
    )
    assert [zone["id"] for zone in result.rulebook["zones"]] == ["chico"]
    assert result.rulebook["services"][0]["zone_ids"] is None
    assert result.left_out == ["zones: Mars"]


def test_a_rule_without_any_source() -> None:
    result = check({"profile": {"phone": "222 555 7777", "currency": "USD"}}, [])
    assert result.rulebook["profile"]["phone"] is None
    assert result.rulebook["profile"]["currency"] is None
    assert result.notes == []
