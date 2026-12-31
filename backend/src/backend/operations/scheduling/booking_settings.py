"""How the owner wants visits to be planned."""

from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.contract import get_live_rules
from backend.operations.scheduling.models import BookingChoice
from backend.platform.errors import ConflictError
from backend.platform.identity.models import User


@dataclass(frozen=True)
class BookingSettings:
    # How long a team is busy with one visit, including the drive.
    visit_minutes: int
    # Only for services that take longer or shorter, such as {"deep_cleaning": 240}.
    service_minutes: dict[str, int]
    # The customer hears "between 10 and 12". That is a window of 120 minutes.
    window_minutes: int
    # The first visit that we offer starts at least this many hours from now.
    notice_hours: int
    # And the last one at most this many days from now.
    days_ahead: int

    def find_minutes(self, service_id: str) -> int:
        return self.service_minutes.get(service_id, self.visit_minutes)


async def get_booking_settings(session: AsyncSession) -> BookingSettings | None:
    """Return the newest choice. None: the owner did not choose yet."""
    choice = await session.scalar(
        select(BookingChoice).order_by(BookingChoice.id.desc()).limit(1)
    )
    if choice is None:
        return None
    return BookingSettings(
        visit_minutes=choice.visit_minutes,
        service_minutes=choice.service_minutes,
        window_minutes=choice.window_minutes,
        notice_hours=choice.notice_hours,
        days_ahead=choice.days_ahead,
    )


async def choose_booking_settings(
    session: AsyncSession, user: User, settings: BookingSettings
) -> BookingSettings:
    live = await get_live_rules(session)
    known = {service.id for service in live.rulebook.services} if live else set()
    # A typing mistake would silently give that service the standard length.
    if unknown := sorted(settings.service_minutes.keys() - known):
        raise ConflictError(f"The rulebook has no service {', '.join(unknown)}")
    session.add(BookingChoice(**asdict(settings), chosen_by=user.id))
    await session.commit()
    return settings
