"""Checks if a quote from a document really proves a rule (rule B5).

An AI model found the rules, and a model can make mistakes. So this is ordinary
code, and it is strict. If it is not sure, the answer is no, and the owner is asked.
"""

import re
from datetime import date, time
from decimal import Decimal
from typing import Any

CLOCK = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?m\b|\b(\d{1,2}):(\d{2})\b")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
LONG_WORD = 4
LETTERS_TO_COMPARE = 6


def words_in(text: str) -> list[str]:
    """Only the words and numbers. So lines, commas and capitals do not matter."""
    return re.findall(r"\w+", text.casefold())


def contains(text: str, quote: str) -> bool:
    """Are the words of the quote in the text, next to each other?"""
    quoted = words_in(quote)
    return bool(quoted) and f" {' '.join(quoted)} " in f" {' '.join(words_in(text))} "


def proves(quote: str, where: str, value: Any, item_name: str | None) -> bool:
    """Does the quote say what this rule says?

    item_name is the name of the service or fee that the rule belongs to. It must
    be in the quote. Otherwise the price of one service could be "proven" by the
    line about another one.
    """
    field = where.rsplit(".", 1)[-1]
    if field in ("price", "amount"):
        if item_name and not has_all_words(quote, item_name):
            return False
        return proves_price(quote, value)
    if item_name and not shares_a_word(quote, item_name):
        return False

    if ".hours." in where:
        return proves_hours(quote, value)
    if field == "closed_dates":
        return all(proves_date(quote, date.fromisoformat(day)) for day in value)
    if field in ("name", "city") and item_name is None:
        return has_all_words(quote, value)
    if field == "answer":
        # Agents tell this to customers, so it must be the company's own words.
        return contains(quote, value)
    if isinstance(value, str) and field not in ("timezone", "currency"):
        return has_all_numbers(quote, value)
    # For example "offered", or the zones of a service. The quote was found and is
    # about the right thing. Code cannot check more than that.
    return True


def has_all_words(quote: str, text: str) -> bool:
    return set(words_in(text)) <= set(words_in(quote))


def shares_a_word(quote: str, name: str) -> bool:
    """Is the quote about this? Only for names, never for a price.

    A manual says "we do not clean up biohazards", and the agent calls it "Biohazard
    cleanup". So we compare only the beginning of the long words.
    """
    return bool(beginnings(name) & beginnings(quote))


def beginnings(text: str) -> set[str]:
    words = words_in(text)
    long_words = [word for word in words if len(word) >= LONG_WORD]
    return {word[:LETTERS_TO_COMPARE] for word in long_words or words}


def has_all_numbers(quote: str, text: str) -> bool:
    if numbers_in(text) <= numbers_in(quote):
        return True
    # A phone number can be written as 222-555-7777 or (222) 555 7777.
    return re.sub(r"\D", "", text) in re.sub(r"\D", "", quote)


def numbers_in(text: str) -> set[Decimal]:
    return {Decimal(found.replace(",", "")) for found in NUMBER.findall(text)}


def proves_price(quote: str, value: Any) -> bool:
    if isinstance(value, dict):
        if value["type"] == "needs_quote":
            return True
        is_hourly = bool({"hour", "hours", "hourly", "hr"} & set(words_in(quote)))
        if is_hourly != (value["type"] == "hourly"):
            return False
        value = value["amount"]
    return Decimal(value) in numbers_in(quote)


def proves_hours(quote: str, periods: list[dict[str, str]]) -> bool:
    if not periods:
        return "closed" in words_in(quote)
    known = times_in(quote)
    return all(
        time.fromisoformat(moment) in known
        for period in periods
        for moment in (period["opens"], period["closes"])
    )


def times_in(quote: str) -> set[time]:
    """Find every time of the day, such as 8 AM, 6:00 p.m., 18:00 or midnight."""
    text = quote.casefold()
    found = set()
    for hour, minute, half, hour24, minute24 in CLOCK.findall(text):
        hours, minutes = int(hour or hour24), int(minute or minute24 or 0)
        if half:
            hours = hours % 12 + (12 if half == "p" else 0)
        if hours < 24 and minutes < 60:
            found.add(time(hours, minutes))
    if "midnight" in text or "24 hours" in text or "24/7" in text:
        found.add(time(0, 0))
    if "noon" in text:
        found.add(time(12, 0))
    return found


def proves_date(quote: str, day: date) -> bool:
    words = words_in(quote)
    if day.isoformat() in quote:
        return True
    # "1st" is one word, so remove the letters behind the number.
    days = {re.sub(r"(st|nd|rd|th)$", "", word) for word in words}
    month = day.strftime("%B").casefold()
    return (
        str(day.year) in words
        and str(day.day) in days
        and (month in words or month[:3] in words)
    )
