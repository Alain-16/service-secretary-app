"""Finds rules in the tables of a document, and checks them.

In a table, one line does not say what a price is for. That is in the title of the table
and in the title of the column. So the agent first writes down the whole table, and then
says in which cell each rule is. Here we check both against the text of the document.
"""

import re
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import Field

from backend.business_setup.quotes import (
    contains,
    has_all_words,
    numbers_in,
    proves,
    proves_hours,
    proves_price,
    words_in,
)
from backend.business_setup.rulebook import LongText, RulebookPart
from backend.business_setup.sources import RuleAddress

# How many other words may be between the title and its table, such as a short note, and
# between two rows. With more, it could be the title or a row of another table.
WORDS_AFTER_TITLE = 40
WORDS_BETWEEN_ROWS = 15

# A cell with only an amount, such as $140, 1,200.00 or 95 dollars. Not "3 hours".
AMOUNT = re.compile(r"\D{0,4}\d[\d,]*(?:\.\d+)?\s*(?:dollars?|euros?|[A-Z]{3}|[$€£])?")

Number = Annotated[int, Field(ge=1)]


# --- What an agent must return ------------------------------------------------


class TableRow(RulebookPart):
    number: Number
    cells: list[str] = Field(description="The exact words, one text for each column")


class FoundTable(RulebookPart):
    number: Number
    page: Number
    title: LongText | None = Field(
        description="The exact words above the table that say what it is about"
    )
    columns: list[str] = Field(
        description="The exact title of each column, from left to right"
    )
    rows: list[TableRow] = Field(description="Without the row of column titles")
    continues: bool = Field(
        description="True if this is the rest of the table before it, on a new page"
    )


class TableSource(RulebookPart):
    """This rule is in one cell of a table."""

    where: RuleAddress = Field(description="Such as services.weekly_cleaning")
    table: Number
    row: Number
    column: Number = Field(description="The first column is 1")


# --- Is this table really in the document? ------------------------------------


@dataclass(frozen=True)
class Cell:
    """One cell, with everything around it that says what it means."""

    page: int
    title: str
    group: str  # a line in the table for the rows below it, such as "Kitchen"
    columns: list[str]
    cells: list[str]
    index: int

    @property
    def text(self) -> str:
        return self.cells[self.index]

    @property
    def heading(self) -> str:
        return self.columns[self.index]

    @property
    def quote(self) -> str:
        """What the owner sees as the proof."""
        around = [self.title, self.group, self.heading, " ".join(self.cells)]
        return " | ".join(text for text in around if text)


class CheckedTables:
    """The rows that we found in the document, with the title and columns they have."""

    def __init__(self, tables: list[FoundTable], texts: list[str]) -> None:
        self.rows: dict[tuple[int, int], Cell] = {}
        before: FoundTable | None = None
        for table in tables:
            if table.page <= len(texts):
                self.check(table, before, texts)
            before = table

    def check(
        self, table: FoundTable, before: FoundTable | None, texts: list[str]
    ) -> None:
        text = texts[table.page - 1]
        words = words_in(text)
        title, columns = table.title or "", table.columns
        if table.continues and before is not None and before.page == table.page - 1:
            # The titles are on the page before, so we look for them there.
            earlier = words_in(texts[before.page - 1])
            place = find_words(earlier, " ".join(before.columns))
            title, columns, end = before.title or "", before.columns, 0
            title = title if has_title(earlier, title, place) else ""
        else:
            place = find_words(words, " ".join(columns))
            end = place + len(words_in(" ".join(columns))) if place is not None else 0
            title = title if has_title(words, title, place) else ""
        if place is None:
            return

        group = ""
        for row in table.rows:
            row_text = " ".join(row.cells)
            start = find_words(words, row_text, end)
            if start is None or start - end > WORDS_BETWEEN_ROWS:
                continue
            end = start + len(words_in(row_text))
            filled = [cell for cell in row.cells if cell]
            if len(filled) == 1 and len(columns) > 1:
                group = filled[0]
            elif len(row.cells) == len(columns) and has_clear_cells(row, text):
                self.rows[table.number, row.number] = Cell(
                    table.page, title, group, columns, row.cells, 0
                )

    def find_cell(self, source: TableSource) -> Cell | None:
        row = self.rows.get((source.table, source.row))
        if row is None or source.column > len(row.columns):
            return None
        return Cell(
            row.page, row.title, row.group, row.columns, row.cells, source.column - 1
        )


def find_words(words: list[str], text: str, start: int = 0) -> int | None:
    """Return the place where these words follow each other, or None."""
    wanted = words_in(text)
    if not wanted:
        return None
    for place in range(start, len(words) - len(wanted) + 1):
        if words[place : place + len(wanted)] == wanted:
            return place
    return None


def has_title(words: list[str], title: str, table_starts: int | None) -> bool:
    if table_starts is None:
        return False
    earliest = max(0, table_starts - WORDS_AFTER_TITLE - len(words_in(title)))
    return contains(" ".join(words[earliest:table_starts]), title)


def has_clear_cells(row: TableRow, text: str) -> bool:
    """In plain text, you cannot see which cell of a row is empty. A dash you can see."""
    if all(words_in(cell) for cell in row.cells):
        return True
    if not all(row.cells):
        return False
    return " ".join(" ".join(row.cells).split()) in " ".join(text.split())


# --- Does this cell prove the rule? -------------------------------------------


def cell_proves(cell: Cell, where: str, value: Any, item_name: str | None) -> bool:
    field = where.rsplit(".", 1)[-1]
    everything = " ".join([cell.title, cell.group, cell.heading, *cell.cells])
    if ".hours." in where:
        return proves_hours(cell.text, value)
    if field == "answer":
        # The company's own words: only this row, as it is in the document.
        return contains(" ".join(cell.cells), value)
    if field not in ("price", "amount"):
        return proves(everything, where, value, item_name)

    if item_name is None or not has_all_words(everything, item_name):
        return False
    if not proves_price(f"{cell.title} {cell.heading} {cell.text}", value):
        return False
    amount = value.get("amount") if isinstance(value, dict) else value
    if amount is None:
        return True  # a person must look at the work first
    return numbers_in(str(amount)) <= numbers_in(cell.text) and names_column(
        cell, item_name
    )


def names_column(cell: Cell, item_name: str) -> bool:
    """If the row has several amounts, the name must say which of them this is.

    Otherwise the weekly price could go live as "the" price of the service.
    """
    others = [
        heading
        for index, heading in enumerate(cell.columns)
        if index != cell.index and AMOUNT.fullmatch(cell.cells[index].strip())
    ]
    if not others:
        return True
    # Without the part between brackets, such as "Monthly (10% off)".
    short = re.sub(r"\(.*?\)", " ", cell.heading)
    named = [heading for heading in others if is_named(item_name, heading)]
    return is_named(item_name, short) and all(
        # "Deep clean" is also in "Deep clean weekly". Then the longest one counts.
        contains(short, heading)
        for heading in named
    )


def is_named(item_name: str, heading: str) -> bool:
    return contains(item_name, re.sub(r"\(.*?\)", " ", heading))
