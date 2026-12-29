"""The price check: which amounts it finds, and which replies it refuses."""

from decimal import Decimal

import pytest

from backend.assistant.agents.receptionist.agent import Reply
from backend.assistant.agents.receptionist.prices import check_prices, find_amounts
from backend.assistant.evals.receptionist import RULES
from backend.business_setup.contract import Rulebook


@pytest.mark.parametrize(
    ("text", "amounts"),
    [
        ("Drain cleaning costs 180 dollars.", ["180"]),
        ("It is $180.00, or $1,200 for both.", ["180", "1200"]),
        ("That is 180 Canadian dollars per visit.", ["180"]),
        ("CAD 180, C$95 or 95.50 CAD", ["180", "95", "95.5"]),
        ("Cela coûte 1 200,50 $ ou 180 dollars canadiens.", ["1200.5", "180"]),
        ("Between 100 and 180 dollars", ["100", "180"]),
        ("100-180 dollars, or $120–150", ["100", "180", "120", "150"]),
        ("5000 RWF", ["5000"]),
        ("$120/hour", ["120"]),
        # These are not money.
        ("We are open from 8:00 to 17:00, call 250-555-0142.", []),
        ("On Tuesday 12 January 2027 we come at 10.", []),
        ("$180 and 2 technicians for 3 hours", ["180"]),
        ("We come at 10 $180 is the price", ["180"]),
        ("A heater of 50 pounds, 40 gallons", []),
    ],
)
def test_finding_amounts(text: str, amounts: list[str]) -> None:
    assert find_amounts(text, "RWF") == {Decimal(amount) for amount in amounts}


def reply(text: str) -> Reply:
    return Reply(reply=text, message_for_owner=None, unknown=[])


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        ("Drain cleaning costs 180 dollars per visit.", None),
        ("Leak repair is $120.00 per hour.", None),
        ("We are closed on Sunday. Call 250-555-0142.", None),
        ("Drain cleaning costs 150 dollars.", "150"),
        ("Two hours of leak repair cost 240 dollars.", "240"),
        ("It costs $180, and for you only $5.", "5"),
    ],
)
def test_only_amounts_from_the_rules(text: str, wrong: str | None) -> None:
    problem = check_prices(RULES, reply(text))
    assert (problem is None) if wrong is None else f"rules: {wrong}." in problem


def test_fees_and_approved_answers_count_too() -> None:
    rules = Rulebook.model_validate(
        {
            "services": [
                {
                    "id": "roof",
                    "name": "Roof",
                    "offered": True,
                    "price": {"type": "needs_quote"},
                }
            ],
            "fees": [
                {"id": "late", "name": "Late", "amount": "50"},
                {"id": "far", "name": "Far", "when_it_applies": "Below $300"},
            ],
            "approved_answers": [
                {"id": "a", "question": "Deposit?", "answer": "We ask 75 dollars."}
            ],
        }
    )
    assert check_prices(rules, reply("$50, $75 and $300")) is None
    assert "20" in check_prices(rules, reply("$20"))
