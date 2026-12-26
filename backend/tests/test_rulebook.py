"""The rulebook: what it accepts, its versions, and who may publish."""

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import Login
from httpx2 import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.business_setup.changes import find_changes
from backend.business_setup.contract import get_live_rules
from backend.business_setup.models import PolicyVersion
from backend.business_setup.rulebook import Rulebook
from backend.platform.identity.models import Role

pytestmark = pytest.mark.anyio

VERSIONS = "/rulebook/versions"
SAMPLE_DRAFT = json.loads((Path(__file__).parent / "sample_draft.json").read_text())
SAMPLE = copy.deepcopy(SAMPLE_DRAFT["rulebook"])
# The sample has two sources that disagree about this fee. Most tests need one.
SAMPLE["fees"][0]["amount"] = "120.00"


@pytest.fixture
def rules() -> dict[str, Any]:
    """A fresh copy of the sample, which a test may change."""
    return copy.deepcopy(SAMPLE)


async def save(
    browser: AsyncClient, rules: dict[str, Any], based_on: int | None = None
) -> int:
    draft = {"rulebook": rules, "based_on": based_on}
    answer = await browser.post(VERSIONS, json=draft)
    assert answer.status_code == 201, answer.text
    return answer.json()["number"]


async def publish(browser: AsyncClient, number: int) -> int:
    return (await browser.post(f"{VERSIONS}/{number}/publish")).status_code


def set_call_out_fee(rules: dict[str, Any], amount: str) -> dict[str, Any]:
    rules["fees"][0]["amount"] = amount
    return rules


# --- What a rulebook accepts --------------------------------------------------


def test_unknown_is_not_the_same_as_closed_or_free() -> None:
    rulebook = Rulebook.model_validate(SAMPLE)
    assert rulebook.locations[0].hours.saturday == []
    assert rulebook.locations[0].hours.sunday is None
    assert next(s for s in rulebook.services if s.id == "tap_repair").price is None


def test_saving_and_reading_changes_nothing() -> None:
    rulebook = Rulebook.model_validate(SAMPLE)
    stored = json.loads(json.dumps(rulebook.model_dump(mode="json")))
    assert Rulebook.model_validate(stored) == rulebook
    assert stored["fees"][0]["amount"] == "120.00"


def set_monday(rules: dict[str, Any], *periods: tuple[str, str]) -> None:
    rules["locations"][0]["hours"]["monday"] = [
        {"opens": opens, "closes": closes} for opens, closes in periods
    ]


@pytest.mark.parametrize(
    "break_rules",
    [
        lambda r: r["services"][0].update(zone_ids=["vernon"]),
        lambda r: r["services"][0].update(zone_ids=[]),
        lambda r: r["services"].append(r["services"][0]),
        lambda r: r["services"][0].update(price={"type": "fixed"}),
        lambda r: r["services"][0].update(price={"type": "free"}),
        lambda r: r["services"][0].update(id="Drain Cleaning"),
        lambda r: r["fees"][0].update(amount="-5"),
        lambda r: r["fees"][0].update(amount="1.999"),
        lambda r: r["fees"][0].update(amount="NaN"),
        lambda r: r["profile"].update(timezone="Canada/Kelowna"),
        lambda r: r["profile"].update(name="  "),
        lambda r: r["locations"][0].update(closed_date=["2027-01-01"]),
        lambda r: r["locations"][0].update(closed_dates=["Friday"]),
        lambda r: set_monday(r, ("17:00", "08:00")),
        lambda r: set_monday(r, ("08:00Z", "17:00")),
        lambda r: set_monday(r, ("08:00", "13:00"), ("12:00", "17:00")),
        lambda r: set_monday(r, ("08:00", "00:00"), ("12:00", "17:00")),
    ],
)
def test_wrong_rules_are_refused(rules: dict[str, Any], break_rules: Any) -> None:
    break_rules(rules)
    with pytest.raises(ValidationError):
        Rulebook.model_validate(rules)


@pytest.mark.parametrize(
    "periods",
    [
        [("00:00", "00:00")],
        [("18:00", "00:00")],
        [("13:00", "17:00"), ("08:00", "12:00")],
        [("08:00", "12:00"), ("12:00", "17:00")],
    ],
)
def test_unusual_hours_are_accepted(rules: dict[str, Any], periods: Any) -> None:
    set_monday(rules, *periods)
    Rulebook.model_validate(rules)


# --- What the owner reads -----------------------------------------------------


def test_only_real_changes_are_shown(rules: dict[str, Any]) -> None:
    before = Rulebook.model_validate(SAMPLE)
    set_call_out_fee(rules, "130.00")
    rules["services"].reverse()  # another order is not a change
    rules["zones"].append({"id": "vernon", "name": "Vernon"})
    del rules["approved_answers"][0]

    changes = find_changes(before, Rulebook.model_validate(rules))
    assert {(c.where, str(c.before), str(c.after)) for c in changes} >= {
        ("fees.call_out.amount", "120.00", "130.00"),
        ("zones.vernon", "None", "{'id': 'vernon', 'name': 'Vernon'}"),
    }
    assert {c.where.split(".")[0] for c in changes} == {
        "fees",
        "zones",
        "approved_answers",
    }
    assert find_changes(before, before) == []


# --- Versions -----------------------------------------------------------------


async def test_agents_see_a_change_only_after_publishing(
    login: Login, session_factory, rules: dict[str, Any]
) -> None:
    async def live_fee() -> tuple[int, str] | None:
        async with session_factory() as session:
            live = await get_live_rules(session)
            return live and (live.version, str(live.rulebook.fees[0].amount))

    owner = await login("ana@example.com")
    first = await save(owner, rules)
    assert await live_fee() is None

    assert await publish(owner, first) == 204
    assert await live_fee() == (first, "120.00")

    second = await save(owner, set_call_out_fee(rules, "130.00"), first)
    assert await live_fee() == (first, "120.00")
    changes = (await owner.get(f"{VERSIONS}/{second}/review")).json()["changes"]
    assert [(c["where"], c["before"], c["after"]) for c in changes] == [
        ("fees.call_out.amount", "120.00", "130.00")
    ]

    assert await publish(owner, second) == 204
    assert await live_fee() == (second, "130.00")

    # Going back is a new version too, so the history stays complete.
    third = (await owner.post(f"{VERSIONS}/{first}/copy")).json()["number"]
    assert await publish(owner, third) == 204
    assert await live_fee() == (third, "120.00")

    history = (await owner.get(VERSIONS)).json()
    assert [(v["number"], v["status"]) for v in history] == [
        (third, "published"),
        (second, "retired"),
        (first, "retired"),
    ]
    old = (await owner.get(f"{VERSIONS}/{second}")).json()
    assert old["rulebook"]["fees"][0]["amount"] == "130.00"


async def test_an_outdated_draft_cannot_undo_newer_rules(
    login: Login, rules: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    first, second = await save(owner, rules), await save(owner, rules)
    assert await publish(owner, first) == 204
    assert await publish(owner, second) == 409
    assert await publish(owner, first) == 409  # already published
    # Work that started before the publication cannot even be saved.
    late = await owner.post(VERSIONS, json={"rulebook": rules, "based_on": None})
    assert late.status_code == 409
    assert await publish(owner, 999) == 404


async def test_two_publications_at_once_leave_one_live_version(
    login: Login, session_factory, rules: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    drafts = [await save(owner, rules) for _ in range(4)]

    async with session_factory() as session:
        # Hold the lock, so that all four really wait at the same moment.
        await session.execute(
            text("LOCK TABLE policy_versions IN SHARE ROW EXCLUSIVE MODE")
        )
        publishing = [asyncio.create_task(publish(owner, n)) for n in drafts]
        await asyncio.sleep(0.3)
        assert not any(task.done() for task in publishing)
        # Agents can still read the rules in the meantime.
        async with session_factory() as agent:
            assert await asyncio.wait_for(get_live_rules(agent), timeout=2) is None
        await session.rollback()

    assert sorted(await asyncio.gather(*publishing)) == [204, 409, 409, 409]


async def test_the_database_allows_one_published_version(
    login: Login, session_factory, rules: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    await save(owner, rules)
    await publish(owner, await save(owner, rules))
    async with session_factory() as session:
        for version in await session.scalars(select(PolicyVersion)):
            version.status = "published"
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_who_may_do_what(
    login: Login, visitor: AsyncClient, rules: dict[str, Any]
) -> None:
    operator = await login("bob@example.com", Role.ADMINISTRATOR)
    tom = await login("tom@example.com", Role.TECHNICIAN)

    draft = await save(operator, rules)
    assert await publish(operator, draft) == 403
    assert (await tom.post(VERSIONS, json={"rulebook": rules})).status_code == 403
    assert (await tom.get(VERSIONS)).status_code == 403
    assert await publish(tom, draft) == 403
    assert (await visitor.get(VERSIONS)).status_code == 401
    assert await publish(await login("ana@example.com"), draft) == 204


async def test_wrong_rules_get_a_clear_answer(
    login: Login, rules: dict[str, Any]
) -> None:
    owner = await login("ana@example.com")
    rules["services"][0]["zone_ids"] = ["vernon"]
    answer = await owner.post(VERSIONS, json={"rulebook": rules})
    assert answer.status_code == 422
    assert "Service drain_cleaning uses unknown zone vernon." in answer.text
