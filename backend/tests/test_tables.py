"""Prices in a table: the title, the column and the row say together what it is."""

from typing import Any

import pytest

from backend.business_setup.proof import FoundRules, Page, ProvenRules, keep_proven

PAGE = """Prices are in dollars, per visit, before tax.
Regular home cleaning
Home size One-time Monthly (10% off) Every 2 weeks (15% off) Weekly (20% off)
1 bedroom, 1 bathroom $140 $126 $119 $112
5 bedrooms, 3 bathrooms $340 $306 $289 $272
Includes dusting, vacuuming, mopping, kitchen surfaces and appliance exteriors, bathrooms
and emptying bins.
Deep, move-in and move-out cleaning
Home size Deep clean Move-in or move-out
1 bedroom, 1 bathroom $240 $280
Offices
Service Time Price
Small office 2 hours $90
Specialist work
Carpets 3 hours —
Late cancellation
Notice given Charge
Less than 24 hours $50"""
NEXT_PAGE = "Page 2\nLarge office 5 hours $240"

COLUMNS = [
    "Home size",
    "One-time",
    "Monthly (10% off)",
    "Every 2 weeks (15% off)",
    "Weekly (20% off)",
]


def table(number: int, title: str | None, columns: list[str], *rows: list[str]) -> dict:
    return {
        "number": number,
        "page": 1,
        "title": title,
        "columns": columns,
        "rows": [{"number": n, "cells": cells} for n, cells in enumerate(rows, 1)],
        "continues": False,
    }


REGULAR = table(
    1,
    "Regular home cleaning",
    COLUMNS,
    ["1 bedroom, 1 bathroom", "$140", "$126", "$119", "$112"],
    ["5 bedrooms, 3 bathrooms", "$340", "$306", "$289", "$272"],
)
OFFICES = table(
    3,
    "Offices",
    ["Service", "Time", "Price"],
    ["Small office", "2 hours", "$90"],
    ["Specialist work"],
    ["Carpets", "3 hours", "—"],
)
SIZE = "5 bedrooms, 3 bathrooms"


def check(
    name: str,
    amount: str | None,
    cell: tuple[int, int, int],
    *tables: dict,
    type_: str = "fixed",
) -> ProvenRules:
    price = {"type": type_, "amount": amount} if amount else None
    number, row, column = cell
    found = FoundRules.model_validate(
        {
            "tables": list(tables),
            "rulebook": {
                "services": [{"id": "x", "name": name, "offered": True, "price": price}]
            },
            "sources": [],
            "table_sources": [
                {"where": "services.x", "table": number, "row": row, "column": column}
            ],
            "conflicts": [],
        }
    )
    return keep_proven(found, [Page(PAGE), Page(NEXT_PAGE)], "prices.pdf")


def price_of(result: ProvenRules) -> Any:
    [service] = result.rulebook["services"]
    return service["price"] and service["price"]["amount"]


@pytest.mark.parametrize(
    ("name", "amount", "column"),
    [
        (f"Regular home cleaning — {SIZE} — One-time", "340", 2),
        (f"Regular home cleaning — {SIZE} — Monthly", "306", 3),
        # The "2" is only in the title of the column. This one was left out before.
        (f"Regular home cleaning — {SIZE} — Every 2 weeks", "289", 4),
        (f"Regular home cleaning — {SIZE} — Weekly", "272", 5),
    ],
)
def test_a_price_in_every_column(name: str, amount: str, column: int) -> None:
    result = check(name, amount, (1, 2, column), REGULAR)
    assert price_of(result) == amount
    assert (result.left_out, result.conflicts) == ([], [])
    note = next(n for n in result.notes if n.where == "services.x.price")
    assert note.place == "page 1"
    assert note.quote.startswith("Regular home cleaning | ")
    assert note.quote.endswith("| 5 bedrooms, 3 bathrooms $340 $306 $289 $272")


@pytest.mark.parametrize(
    ("name", "amount", "column"),
    [
        # The amount of another column.
        (f"Regular home cleaning — {SIZE} — Weekly", "306", 5),
        (f"Regular home cleaning — {SIZE} — Weekly", "306", 3),
        # The name does not say which of the four prices it is.
        (f"Regular home cleaning — {SIZE}", "272", 5),
        # Another service, or another size.
        (f"Deep clean — {SIZE} — Weekly", "272", 5),
        ("Regular home cleaning — 4 bedrooms, 3 bathrooms — Weekly", "272", 5),
        # An amount that is only in the title of the column.
        (f"Regular home cleaning — {SIZE} — Weekly", "20", 5),
        (f"Regular home cleaning — {SIZE} — Weekly", "272", 6),  # no such column
    ],
)
def test_a_wrong_cell_proves_nothing(name: str, amount: str, column: int) -> None:
    result = check(name, amount, (1, 2, column), REGULAR)
    assert not result.rulebook["services"] or price_of(result) is None


def test_a_price_that_is_not_proven_becomes_a_question() -> None:
    result = check(f"Regular home cleaning — {SIZE}", "272", (1, 2, 5), REGULAR)
    [conflict] = result.conflicts
    assert conflict.where == "services.x.price"
    assert conflict.options[0].quote == "5 bedrooms, 3 bathrooms $340 $306 $289 $272"


@pytest.mark.parametrize(
    "change",
    [
        {"columns": ["Home size", "One-time", "Weekly", "Every 2 weeks", "Monthly"]},
        {"columns": COLUMNS[:4]},
        {"rows": [{"number": 2, "cells": [SIZE, "$340", "$306", "$272", "$289"]}]},
        {"rows": [{"number": 2, "cells": [SIZE, "$340 $306", "$289", "$272"]}]},
        {"title": "Deep, move-in and move-out cleaning"},  # of another table
        {"page": 2},
        {"page": 9},
    ],
)
def test_an_invented_table_proves_nothing(change: dict[str, Any]) -> None:
    name = f"Regular home cleaning — {SIZE} — Weekly"
    result = check(name, "272", (1, 2, 5), REGULAR | change)
    assert not result.rulebook["services"] or price_of(result) is None


def test_a_row_of_the_next_table_is_not_taken() -> None:
    """The same words are in both tables: "1 bedroom, 1 bathroom"."""
    wrong = table(
        1,
        "Regular home cleaning",
        COLUMNS,
        ["1 bedroom, 1 bathroom", "$240", "$280"],
    )
    result = check(
        "Regular home cleaning — 1 bedroom, 1 bathroom — One-time",
        "240",
        (1, 1, 2),
        wrong,
    )
    assert result.rulebook["services"] == []
    short = table(
        1, "Regular home cleaning", ["Home size"], ["1 bedroom, 1 bathroom $240 $280"]
    )
    result = check(
        "Regular home cleaning — 1 bedroom, 1 bathroom", "240", (1, 1, 1), short
    )
    assert result.rulebook["services"] == []


def test_one_price_in_a_row_needs_no_name_for_its_column() -> None:
    assert price_of(check("Small office", "90", (3, 1, 3), OFFICES)) == "90"
    # "2 hours" is how long it takes, and not a price for an hour.
    assert price_of(check("Small office", "2", (3, 1, 3), OFFICES)) is None


def test_a_heading_inside_the_table_and_a_dash() -> None:
    result = check("Specialist work — Carpets", None, (3, 3, 3), OFFICES)
    assert [s["name"] for s in result.rulebook["services"]] == [
        "Specialist work — Carpets"
    ]
    assert result.left_out == []


def test_an_answer_can_be_the_words_of_a_row() -> None:
    for answer, is_proven in (("Small office 2 hours $90", True), ("$90 a day", False)):
        found = {
            "tables": [OFFICES],
            "rulebook": {
                "approved_answers": [
                    {"id": "x", "question": "What is a small office?", "answer": answer}
                ]
            },
            "sources": [],
            "table_sources": [
                {"where": "approved_answers.x", "table": 3, "row": 1, "column": 3}
            ],
            "conflicts": [],
        }
        result = keep_proven(FoundRules.model_validate(found), [Page(PAGE)], "a.pdf")
        assert bool(result.rulebook["approved_answers"]) is is_proven


def test_an_empty_cell_makes_the_row_unclear() -> None:
    """From "Carpets 3 hours", nobody can know which cell is empty."""
    unclear = table(
        3, "Offices", ["Service", "Time", "Price"], ["Carpets", "", "3 hours"]
    )
    assert check("Carpets", "3", (3, 1, 3), unclear).rulebook["services"] == []


def test_a_table_that_continues_on_the_next_page() -> None:
    rest = table(4, None, [], ["Large office", "5 hours", "$240"]) | {
        "page": 2,
        "continues": True,
    }
    result = check("Offices — Large office", "240", (4, 1, 3), OFFICES, rest)
    assert price_of(result) == "240"
    alone = check("Offices — Large office", "240", (4, 1, 3), rest)
    assert alone.rulebook["services"] == []


def test_a_price_per_hour_can_be_in_the_title_of_the_column() -> None:
    text = "Service Price per hour\nRepairs $95"
    rates = table(1, None, ["Service", "Price per hour"], ["Repairs", "$95"])
    for type_, expected in (("hourly", "95"), ("fixed", None)):
        found = {
            "tables": [rates],
            "rulebook": {
                "services": [
                    {
                        "id": "x",
                        "name": "Repairs",
                        "offered": True,
                        "price": {"type": type_, "amount": "95"},
                    }
                ]
            },
            "sources": [],
            "table_sources": [
                {"where": "services.x", "table": 1, "row": 1, "column": 2}
            ],
            "conflicts": [],
        }
        result = keep_proven(FoundRules.model_validate(found), [Page(text)], "a.pdf")
        assert price_of(result) == expected


def test_opening_hours_come_from_the_right_column() -> None:
    text = "Kelowna\nDay Office Cleaning\nMonday 8 AM to 5 PM 9 AM to 3 PM"
    hours = table(
        1,
        None,
        ["Day", "Office", "Cleaning"],
        ["Monday", "8 AM to 5 PM", "9 AM to 3 PM"],
    )
    for column, is_proven in ((2, True), (3, False)):
        found = {
            "tables": [hours],
            "rulebook": {
                "locations": [
                    {
                        "id": "main",
                        "city": "Kelowna",
                        "hours": {"monday": [{"opens": "08:00", "closes": "17:00"}]},
                    }
                ]
            },
            "sources": [
                {"where": "locations.main.city", "page": 1, "quote": "Kelowna"}
            ],
            "table_sources": [
                {
                    "where": "locations.main.hours.monday",
                    "table": 1,
                    "row": 1,
                    "column": column,
                }
            ],
            "conflicts": [],
        }
        result = keep_proven(FoundRules.model_validate(found), [Page(text)], "a.pdf")
        [location] = result.rulebook["locations"]
        assert (location["hours"]["monday"] is not None) is is_proven
