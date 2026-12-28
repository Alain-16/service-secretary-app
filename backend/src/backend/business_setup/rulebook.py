"""What a rulebook contains: the facts the agents may tell customers.

One meaning holds everywhere in this file: None is "we do not know this yet".
An agent that finds None takes a message for the owner. It never guesses.
"""

from collections import Counter
from collections.abc import Iterable
from datetime import date, time
from decimal import Decimal
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

MIDNIGHT = time(0, 0)

# A short name that never changes, such as "drain_cleaning". Other parts of the
# rulebook, and later the bookings, use it to point to one service or zone.
Id = Annotated[str, Field(pattern=r"^[a-z0-9_]+$", max_length=60)]
ShortText = Annotated[str, Field(min_length=1, max_length=200)]
LongText = Annotated[str, Field(min_length=1, max_length=2000)]
# Decimal keeps money exact. A normal Python number can turn 0.30 into 0.2999...
Money = Annotated[Decimal, Field(ge=0, max_digits=10, decimal_places=2)]


class RulebookPart(BaseModel):
    """The parent of every class here. It refuses names that we do not know.

    Without this, a misspelled "closed_date" would be dropped silently, and
    customers would be told that the company is open that day.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Profile(RulebookPart):
    name: ShortText | None = None
    timezone: ZoneInfo | None = None
    phone: ShortText | None = None
    website: ShortText | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None


class OpenPeriod(RulebookPart):
    """Closing at 00:00 means midnight, so 00:00 to 00:00 is open all day."""

    opens: time
    closes: time

    @model_validator(mode="after")
    def check_times(self) -> Self:
        if self.opens.tzinfo or self.closes.tzinfo:
            raise ValueError("Write local times, without a timezone.")
        if self.closes != MIDNIGHT and self.closes <= self.opens:
            raise ValueError(
                "Closing must be after opening. Split a night into two days."
            )
        return self


class WeekHours(RulebookPart):
    """An empty list means closed that day. None means we do not know."""

    monday: list[OpenPeriod] | None = None
    tuesday: list[OpenPeriod] | None = None
    wednesday: list[OpenPeriod] | None = None
    thursday: list[OpenPeriod] | None = None
    friday: list[OpenPeriod] | None = None
    saturday: list[OpenPeriod] | None = None
    sunday: list[OpenPeriod] | None = None

    @model_validator(mode="after")
    def check_periods_do_not_overlap(self) -> Self:
        for day in WeekHours.model_fields:
            periods = sorted(getattr(self, day) or [], key=lambda period: period.opens)
            # Compare each period with the next one of the same day.
            for earlier, later in zip(periods, periods[1:], strict=False):
                if earlier.closes == MIDNIGHT or later.opens < earlier.closes:
                    raise ValueError(f"Two opening periods overlap on {day}.")
        return self


class Location(RulebookPart):
    id: Id
    city: ShortText
    address: ShortText | None = None
    hours: WeekHours = WeekHours()
    closed_dates: list[date] | None = None


class Zone(RulebookPart):
    """An area where the company works, such as West Kelowna."""

    id: Id
    name: ShortText


class FixedPrice(RulebookPart):
    type: Literal["fixed"]
    amount: Money


class HourlyPrice(RulebookPart):
    type: Literal["hourly"]
    amount: Money


class NeedsQuote(RulebookPart):
    """The company decided that a person must look at the work first."""

    type: Literal["needs_quote"]


# One of the three. Pydantic reads "type" to know which one it is.
Price = Annotated[FixedPrice | HourlyPrice | NeedsQuote, Field(discriminator="type")]


class Service(RulebookPart):
    id: Id
    name: ShortText
    # False is for work the company refuses, so an agent can say a clear no.
    offered: bool
    zone_ids: Annotated[list[Id], Field(min_length=1)] | None = None
    price: Price | None = None


class Fee(RulebookPart):
    """An amount on top of a service's price, such as a call-out fee."""

    id: Id
    name: ShortText
    amount: Money | None = None
    when_it_applies: LongText | None = None


class ApprovedAnswer(RulebookPart):
    id: Id
    question: ShortText
    answer: LongText


class Rulebook(RulebookPart):
    """All the rules of one company."""

    profile: Profile = Profile()
    locations: list[Location] = []
    zones: list[Zone] = []
    services: list[Service] = []
    fees: list[Fee] = []
    approved_answers: list[ApprovedAnswer] = []

    @model_validator(mode="after")
    def check_ids(self) -> Self:
        """Check the links that PostgreSQL cannot see inside one column."""
        zone_ids = {zone.id for zone in self.zones}
        problems = []
        for service in self.services:
            for unknown in sorted(set(service.zone_ids or []) - zone_ids):
                problems.append(f"Service {service.id} uses unknown zone {unknown}.")

        for part in ("locations", "zones", "services", "fees", "approved_answers"):
            for repeated in find_repeated(item.id for item in getattr(self, part)):
                problems.append(f"The id {repeated} is used twice in {part}.")

        if problems:
            raise ValueError(" ".join(problems))
        return self


def find_repeated(ids: Iterable[str]) -> list[str]:
    return [id_ for id_, count in Counter(ids).items() if count > 1]
