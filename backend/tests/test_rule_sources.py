"""Where rules come from, what is missing, and sources that disagree."""

import copy
from typing import Any

import pytest
from conftest import Login
from httpx2 import AsyncClient, Response
from test_rulebook import SAMPLE, SAMPLE_DRAFT, VERSIONS, publish

from backend.business_setup.gaps import find_gaps
from backend.business_setup.rulebook import Rulebook
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio

FEE = "fees.call_out.amount"
TAP_PRICE = "services.tap_repair.price"


@pytest.fixture
def draft() -> dict[str, Any]:
    """The sample, as an agent would deliver it. A test may change it."""
    return copy.deepcopy(SAMPLE_DRAFT)


async def save(browser: AsyncClient, draft: dict[str, Any]) -> int:
    answer = await browser.post(VERSIONS, json=draft)
    assert answer.status_code == 201, answer.text
    return answer.json()["number"]


async def correct(
    browser: AsyncClient, number: int, where: str, value: Any
) -> Response:
    details = {"where": where, "value": value}
    return await browser.post(f"{VERSIONS}/{number}/corrections", json=details)


async def read(browser: AsyncClient, number: int, part: str = "") -> dict[str, Any]:
    answer = await browser.get(f"{VERSIONS}/{number}{part}")
    assert answer.status_code == 200, answer.text
    return answer.json()


# --- Gaps ---------------------------------------------------------------------


def test_the_owner_is_asked_only_about_what_is_missing() -> None:
    gaps = {
        gap.where: gap.question for gap in find_gaps(Rulebook.model_validate(SAMPLE))
    }
    # Not the price of gas lines, because the company refuses that work.
    assert gaps == {
        "locations.main.hours": "When are you open in Kelowna on Sunday?",
        TAP_PRICE: "What do you charge for Tap repair, or does it need a quote?",
        "services.tap_repair.zone_ids": "In which areas do you offer Tap repair?",
    }


def test_an_empty_rulebook_and_unknown_details_give_questions() -> None:
    assert [g.where for g in find_gaps(Rulebook())] == [
        "profile.name",
        "profile.timezone",
        "profile.currency",
        "locations",
        "zones",
        "services",
    ]

    profile = {
        "name": "New Company",
        "timezone": "America/Vancouver",
        "currency": "CAD",
    }

    vague = Rulebook.model_validate(
        {
            "profile": profile,
            "locations": [{"id": "main", "city": "Kelowna"}],
            "zones": [{"id": "kelowna", "name": "Kelowna"}],
            "services": [{"id": "gas", "name": "Gas", "offered": False}],
            "fees": [{"id": "call_out", "name": "Call-out"}],
        }
    )
    assert [g.where for g in find_gaps(vague)] == [
        "services",
        "locations.main.hours",
        "locations.main.closed_dates",
        FEE,
        "fees.call_out.when_it_applies",
    ]


# --- Sources ------------------------------------------------------------------


async def test_the_review_shows_the_source_of_each_change(
    login: Login, draft: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    review = await read(owner, await save(owner, draft), "/review")
    services = next(c for c in review["changes"] if c["where"] == "services")
    assert "Drain cleaning, all areas: $180" in [
        s["quote"] for s in services["sources"]
    ]
    # Nothing in the document said these two.
    assert review["without_source"] == ["profile.timezone", "profile.currency"]


async def test_a_rule_without_a_source_is_reported(
    login: Login, draft: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    draft["sources"] = [
        note for note in draft["sources"] if note["where"] != "services.drain_cleaning"
    ]
    review = await read(owner, await save(owner, draft), "/review")
    assert "services.drain_cleaning.price" in review["without_source"]
    assert "services.general_repair.price" not in review["without_source"]


@pytest.mark.parametrize(
    "change",
    [
        {"where": "services.roofing"},  # does not exist
        {"where": "services"},  # too broad to prove anything
        {"quote": ""},
        {"kind": "person", "user_id": "0" * 32, "name": "The owner"},
    ],
)
async def test_false_sources_are_refused(
    login: Login, draft: dict[str, Any], change: dict[str, str]
) -> None:
    owner = await login("ana@example.com")
    draft["sources"][0].update(change)
    assert (await owner.post(VERSIONS, json=draft)).status_code == 422


# --- Corrections and conflicts ------------------------------------------------


async def test_the_owner_settles_a_conflict_and_fills_a_gap(
    login: Login, draft: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    operator = await login("bob@example.com", Role.ADMINISTRATOR)
    first = await save(operator, draft)

    assert (await correct(operator, first, FEE, "135.00")).status_code == 403

    second = (await correct(owner, first, FEE, "135.00")).json()["number"]
    price = {"type": "fixed", "amount": "95.00"}
    # Filling a gap is not choosing between sources, so the operator may do it.
    third = (await correct(operator, second, TAP_PRICE, price)).json()["number"]
    assert await publish(owner, third) == 204

    assert len((await read(owner, first))["conflicts"]) == 1  # history stays
    final = await read(owner, third)
    assert final["conflicts"] == []
    assert final["rulebook"]["fees"][0]["amount"] == "135.00"
    people = [note for note in final["sources"] if note["kind"] == "person"]
    assert [note["where"] for note in people] == [FEE, TAP_PRICE]


async def test_a_correction_replaces_the_old_source(
    login: Login, draft: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    draft["conflicts"] = []
    first = await save(owner, draft)
    assert await publish(owner, first) == 204

    drain = "services.drain_cleaning"
    price = {"type": "fixed", "amount": "190.00"}
    second = (await correct(owner, first, f"{drain}.price", price)).json()["number"]
    changes = (await read(owner, second, "/review"))["changes"]
    assert [(c["where"], c["before"], c["after"]) for c in changes] == [
        (f"{drain}.price.amount", "180.00", "190.00")
    ]
    # The quote "$180" must not stand next to the new price.
    assert [s["kind"] for s in changes[0]["sources"]] == ["person"]

    third = (await correct(owner, second, drain, None)).json()["number"]
    removed = await read(owner, third)
    assert drain not in {f"services.{s['id']}" for s in removed["rulebook"]["services"]}
    assert not [n for n in removed["sources"] if n["where"].startswith(drain)]


async def test_a_service_can_be_added(login: Login, draft: dict[str, Any]) -> None:
    owner = await login("ana@example.com")
    first = await save(owner, draft)
    service = {"id": "another_id", "name": "Leak search", "offered": True}
    answer = await correct(owner, first, "services.leak_search", service)
    rulebook = (await read(owner, answer.json()["number"]))["rulebook"]
    assert rulebook["services"][-1]["id"] == "leak_search"


@pytest.mark.parametrize(
    ("where", "value"),
    [
        ("services.roofing.price", {"type": "needs_quote"}),
        ("services.roofing", None),
        ("services.tap_repair.cost", "95.00"),
        ("services.tap_repair.price.amount", "95.00"),  # no price type yet
        ("locations.main.closed_dates.first", "2027-01-01"),
        ("locations.main.hours.monday.first", None),
        (TAP_PRICE, "95 dollars"),
        ("services.tap_repair", "yes"),
        ("services.tap_repair.zone_ids", ["vernon"]),
        ("zones.kelowna", None),  # services still use it
        ("services", None),
    ],
)
async def test_wrong_corrections_are_refused(
    login: Login, draft: dict[str, Any], where: str, value: Any
) -> None:
    owner = await login("ana@example.com")
    first = await save(owner, draft)
    answer = await correct(owner, first, where, value)
    assert answer.status_code == 422, answer.text
    assert len((await owner.get(VERSIONS)).json()) == 1


async def test_an_old_version_cannot_be_corrected(
    login: Login, draft: dict[str, Any]
) -> None:
    """Otherwise a correction would quietly bring back all its other old rules."""
    owner = await login("ana@example.com")
    draft["conflicts"] = []
    first, waiting = await save(owner, draft), await save(owner, draft)
    await publish(owner, first)
    second = (await correct(owner, first, FEE, "130.00")).json()["number"]
    await publish(owner, second)
    for outdated in (first, waiting):
        assert (await correct(owner, outdated, FEE, "140.00")).status_code == 409


async def test_a_copy_keeps_its_conflicts(login: Login, draft: dict[str, Any]) -> None:
    owner = await login("ana@example.com")
    first = await save(owner, draft)
    copied = (await owner.post(f"{VERSIONS}/{first}/copy")).json()["number"]
    assert len((await read(owner, copied))["conflicts"]) == 1


async def test_a_rule_in_doubt_never_goes_live(
    login: Login, draft: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    draft["rulebook"]["fees"][0]["amount"] = "120.00"
    assert await publish(owner, await save(owner, draft)) == 409

    # But if the rule is empty, the others do not have to wait for it.
    draft["rulebook"]["fees"][0]["amount"] = None
    number = await save(owner, draft)
    assert await publish(owner, number) == 204
    review = await read(owner, number, "/review")
    assert [c["where"] for c in review["conflicts"]] == [FEE]
    assert FEE not in [gap["where"] for gap in review["gaps"]]  # not asked twice
