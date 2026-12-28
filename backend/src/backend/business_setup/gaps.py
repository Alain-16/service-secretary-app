"""Finds what the agents would need to know but the rulebook does not say."""

from pydantic import BaseModel

from backend.business_setup.rulebook import Location, Profile, Rulebook, WeekHours


class Gap(BaseModel):
    """One question for the owner, and the address where the answer belongs."""

    where: str
    question: str


def find_gaps(rulebook: Rulebook) -> list[Gap]:
    gaps = find_profile_gaps(rulebook.profile)
    if not rulebook.locations:
        gaps.append(Gap(where="locations", question="Where is your company located?"))
    if not rulebook.zones:
        gaps.append(Gap(where="zones", question="In which areas do you work?"))
    if not any(service.offered for service in rulebook.services):
        gaps.append(Gap(where="services", question="Which services do you offer?"))

    for location in rulebook.locations:
        gaps += find_location_gaps(location)

    for service in rulebook.services:
        # Nobody needs the price of work that the company refuses.
        if not service.offered:
            continue
        place = f"services.{service.id}"
        if service.price is None:
            question = (
                f"What do you charge for {service.name}, or does it need a quote?"
            )
            gaps.append(Gap(where=f"{place}.price", question=question))
        if service.zone_ids is None:
            question = f"In which areas do you offer {service.name}?"
            gaps.append(Gap(where=f"{place}.zone_ids", question=question))

    for fee in rulebook.fees:
        place = f"fees.{fee.id}"
        if fee.amount is None:
            question = f"How much is this fee: {fee.name}?"
            gaps.append(Gap(where=f"{place}.amount", question=question))
        if fee.when_it_applies is None:
            question = f"When do you charge this fee: {fee.name}?"
            gaps.append(Gap(where=f"{place}.when_it_applies", question=question))
    return gaps


def find_profile_gaps(profile: Profile) -> list[Gap]:
    questions = {
        "name": "What is the name of your company?",
        "timezone": "In which time zone do you work?",
        "currency": "In which currency are your prices?",
    }
    return [
        Gap(where=f"profile.{name}", question=question)
        for name, question in questions.items()
        if getattr(profile, name) is None
    ]


def find_location_gaps(location: Location) -> list[Gap]:
    gaps = []
    place = f"locations.{location.id}"
    # One question for all the missing days, not seven.
    days = [
        day.capitalize()
        for day in WeekHours.model_fields
        if getattr(location.hours, day) is None
    ]
    if days:
        question = f"When are you open in {location.city} on {', '.join(days)}?"
        gaps.append(Gap(where=f"{place}.hours", question=question))
    if location.closed_dates is None:
        question = f"On which dates is {location.city} closed, such as holidays?"
        gaps.append(Gap(where=f"{place}.closed_dates", question=question))
    return gaps
