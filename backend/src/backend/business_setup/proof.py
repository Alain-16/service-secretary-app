"""Keeps the rules that a document proves, and turns the others into questions."""

from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import Field, ValidationError

from backend.business_setup.paths import is_inside, is_known, name_items, replace_value
from backend.business_setup.quotes import contains, proves
from backend.business_setup.rulebook import LongText, Rulebook, RulebookPart
from backend.business_setup.sources import (
    Conflict,
    ConflictOption,
    ImportedNote,
    RuleAddress,
    list_known_rules,
)
from backend.business_setup.tables import (
    Cell,
    CheckedTables,
    FoundTable,
    TableSource,
    cell_proves,
)

# --- What an agent must return ------------------------------------------------


class Quote(RulebookPart):
    page: Annotated[int, Field(ge=1)]
    quote: LongText = Field(description="The exact words on that page")


class FoundSource(Quote):
    where: RuleAddress = Field(description="Such as services.drain_cleaning.price")


class FoundOption(Quote):
    value: Any = Field(description="In the same form as in the rulebook")


class FoundConflict(RulebookPart):
    where: RuleAddress
    options: Annotated[list[FoundOption], Field(min_length=2)]


class FoundRules(RulebookPart):
    """The rules in one document, with the place where each one was found."""

    # First of all, so the agent studies the tables before it fills in the rules.
    tables: list[FoundTable] = Field(
        default=[], description="Every table with prices, fees or opening hours"
    )
    rulebook: Rulebook
    sources: list[FoundSource] = Field(description="Rules from normal text")
    table_sources: list[TableSource] = Field(
        default=[], description="Rules from the tables above"
    )
    conflicts: list[FoundConflict] = Field(
        description="Rules about which the document contradicts itself"
    )


# --- The pages of the document ------------------------------------------------


@dataclass(frozen=True)
class Page:
    """The text of one page.

    is_picture means that OCR or an AI model read it, so a mistake is more likely than
    on a page with real text. The text is None if nobody could read the page.
    """

    text: str | None
    is_picture: bool = False


# --- Checking -----------------------------------------------------------------


@dataclass
class ProvenRules:
    rulebook: dict[str, Any]
    notes: list[ImportedNote] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    # Services, zones and so on that we could not prove at all.
    left_out: list[str] = field(default_factory=list)


def keep_proven(found: FoundRules, pages: list[Page], document: str) -> ProvenRules:
    """Check every rule. What is not proven becomes unknown, or a question."""
    rules = join_lines(found.rulebook.model_dump(mode="json"))
    result = ProvenRules(rulebook=rules)
    for conflict in found.conflicts:
        ask_owner(result, conflict.where, conflict.options, pages, document)

    # The quotes of a conflict also prove that the service or fee itself exists. The
    # agent often gives no other source for it, and then the question would get lost.
    sources = found.sources + [
        FoundSource(
            where=".".join(conflict.where.split(".")[:2]),
            page=option.page,
            quote=option.quote,
        )
        for conflict in found.conflicts
        for option in conflict.options
    ]
    tables = CheckedTables(found.tables, [page.text or "" for page in pages])
    for where in list_known_rules(result.rulebook):
        if not is_known(result.rulebook, where):
            continue  # it was a part of something that we left out
        value = read_value(result.rulebook, where)
        name = find_item_name(result.rulebook, where)
        about_this = [s for s in sources if is_inside(where, s.where)]
        proof = next(
            (
                source
                for source in about_this
                if source.page <= len(pages)
                and contains(pages[source.page - 1].text or "", source.quote)
                and proves(source.quote, where, value, name)
            ),
            None,
        )
        cells = [
            cell
            for source in found.table_sources
            if is_inside(where, source.where)
            and (cell := tables.find_cell(source)) is not None
        ]
        good_cell = next((c for c in cells if cell_proves(c, where, value, name)), None)
        if proof is not None:
            place = describe_place(proof, pages, document)
            result.notes.append(ImportedNote(where=where, **place))
        elif good_cell is not None:
            place = describe_place(good_cell, pages, document)
            result.notes.append(ImportedNote(where=where, **place))
        else:
            options = [
                FoundOption(value=value, page=source.page, quote=source.quote)
                for source in about_this
            ] + [
                FoundOption(value=value, page=cell.page, quote=" ".join(cell.cells))
                for cell in cells
            ]
            ask_owner(result, where, options, pages, document)

    # An item that we left out takes its notes and its questions with it.
    result.notes = [n for n in result.notes if is_known(result.rulebook, n.where)]
    result.conflicts = [
        c for c in result.conflicts if is_known(result.rulebook, parent_of(c.where))
    ]
    return result


def join_lines(value: Any) -> Any:
    """In a PDF, a sentence is cut into lines. Put it together again."""
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        return [join_lines(item) for item in value]
    if isinstance(value, dict):
        return {name: join_lines(item) for name, item in value.items()}
    return value


def ask_owner(
    result: ProvenRules,
    where: str,
    options: list[FoundOption],
    pages: list[Page],
    document: str,
) -> None:
    """Make this rule unknown, and keep what we found as a question."""
    if not make_unknown(result, where):
        return
    # Only show quotes that exist. An invented quote would mislead the owner.
    real = [
        ConflictOption(value=option.value, **describe_place(option, pages, document))
        for option in options
        if option.page <= len(pages)
        and contains(pages[option.page - 1].text or "", option.quote)
    ]
    if real:
        result.conflicts.append(Conflict(where=where, options=real))


def make_unknown(result: ProvenRules, where: str) -> bool:
    """Empty one rule. Return False if its whole item had to go instead."""
    try:
        emptied = replace_value(result.rulebook, where, None)
        result.rulebook = Rulebook.model_validate(emptied).model_dump(mode="json")
        return is_known(result.rulebook, parent_of(where))
    except KeyError:
        return False  # the agent named a place that does not exist
    except ValidationError:
        # For example the name of a service. A service without a name is useless.
        leave_out(result, *where.split(".")[:2])
        return False


def leave_out(result: ProvenRules, part: str, item_id: str) -> None:
    item = name_items(result.rulebook[part])[item_id]
    title = item.get("name") or item.get("question") or item.get("city")
    result.left_out.append(f"{part}: {title}")
    if part == "zones":
        # We do not know any more where these services are offered.
        for service in result.rulebook["services"]:
            if item_id in (service["zone_ids"] or []):
                service["zone_ids"] = None
    result.rulebook = replace_value(result.rulebook, f"{part}.{item_id}", None)


def parent_of(where: str) -> str:
    return where.rpartition(".")[0]


def read_value(rules: Any, where: str) -> Any:
    for name in where.split("."):
        rules = name_items(rules)[name]
    return rules


def find_item_name(rules: dict[str, Any], where: str) -> str | None:
    """Return the name of the service or fee that this rule belongs to."""
    part, item_id, *_ = where.split(".")
    if part not in ("services", "fees"):
        return None
    return name_items(rules[part])[item_id]["name"]


def describe_place(
    quote: Quote | Cell, pages: list[Page], document: str
) -> dict[str, str]:
    # The owner can look at the rules from pictures with extra care.
    is_picture = pages[quote.page - 1].is_picture
    return {
        "kind": "document",
        "name": document,
        "place": f"page {quote.page}{' (picture)' if is_picture else ''}",
        "quote": join_lines(quote.quote),
    }
