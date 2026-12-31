import re
from decimal import Decimal

from backend.assistant.agents.receptionist.agent import Reply
from backend.business_setup.contract import Rulebook

NUMBER = r"(?<![\d.,])(?:\d{1,3}(?:[ ,.\u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,2})?(?!\d)"
SYMBOL = r"[$€£]"
WORDS = "dollars?|bucks?|euros?|CAD|USD|EUR|GBP"


def find_amounts(text: str, currency: str | None = None) -> set[Decimal]:
    """Find amounts of money, such as "$180", "180 Canadian dollars" or "CAD 180".

    A number without a currency is something else, such as a time or a phone number.
    """
    words = rf"\b(?:{WORDS}|{currency})\b" if currency else rf"\b(?:{WORDS})\b"
    before = rf"(?:{SYMBOL}|{words})\s?{NUMBER}(?:\s?[-–]\s?{NUMBER})?"
    # Also "100 to 180 dollars", and one word in between, such as "Canadian".
    after = (
        rf"{NUMBER}(?:\s?(?:[-–]|to|or|and)\s?{NUMBER})?"
        rf"(?:\s?{SYMBOL}(?!\s?\d)|\s?(?:[^\W\d]+\s)?{words})"
    )
    return {
        to_decimal(number)
        for found in re.finditer(f"{before}|{after}", text, re.IGNORECASE)
        for number in re.findall(NUMBER, found[0])
    }


def to_decimal(number: str) -> Decimal:
    whole, cents = re.fullmatch(r"(.+?)(?:[.,](\d{1,2}))?", number).groups()
    return Decimal(f"{re.sub(r'[^0-9]', '', whole)}.{cents or 0}")


def list_known_amounts(rules: Rulebook) -> set[Decimal]:
    prices = [service.price for service in rules.services]
    # A price of the type "needs_quote" has no amount.
    amounts = {getattr(price, "amount", None) for price in prices}
    amounts |= {fee.amount for fee in rules.fees}
    texts = [answer.answer for answer in rules.approved_answers]
    texts += [fee.when_it_applies or "" for fee in rules.fees]
    for text in texts:
        amounts |= find_amounts(text, rules.profile.currency)
    return amounts - {None}


def find_wrong_amounts(rules: Rulebook, text: str) -> str:
    """Return the amounts that are not in the rules, such as "100, 150.50"."""
    found = find_amounts(text, rules.profile.currency)
    return ", ".join(map(str, sorted(found - list_known_amounts(rules))))


def check_prices(rules: Rulebook, reply: Reply) -> str | None:
    """Return what is wrong, in words for the model, or None if all is well."""
    wrong = find_wrong_amounts(rules, reply.reply)
    if not wrong:
        return None
    return (
        f"These amounts are not in the rules: {wrong}. Write the"
        " reply again, only with amounts from the rules. If the rules do not have the"
        " price, say so and take a message for the owner."
    )


def check_spoken_prices(rules: Rulebook, text: str) -> str | None:
    """The same check for a call. The caller has already heard this text."""
    wrong = find_wrong_amounts(rules, text)
    if not wrong:
        return None
    return (
        f"You just said an amount that is not in the rules: {wrong}. Correct this now,"
        " in one short sentence, and do not say the wrong amount again. If the rules do"
        " not have the price, say that you will ask the owner, and take a message."
    )
