"""The people who can take over a phone call from the receptionist."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.business_setup.models import TransferChoice
from backend.business_setup.opening_hours import is_open
from backend.business_setup.rulebook import Rulebook
from backend.platform.identity.models import User


@dataclass(frozen=True)
class TransferNumbers:
    """The agents never see these. They may be somebody's private number."""

    office: str | None = None  # during opening hours
    urgent: str | None = None  # outside opening hours, and only if it is urgent

    def choose(self, rules: Rulebook, is_urgent: bool) -> str | None:
        """Whom do we call now? None: nobody."""
        if self.office is not None and is_open(rules):
            return self.office
        return self.urgent if is_urgent else None


async def get_transfer_numbers(session: AsyncSession) -> TransferNumbers:
    """Return the newest choice. Before the first one, there is nobody."""
    choice = await session.scalar(
        select(TransferChoice).order_by(TransferChoice.id.desc()).limit(1)
    )
    if choice is None:
        return TransferNumbers()
    return TransferNumbers(choice.office_number, choice.urgent_number)


async def choose_transfer_numbers(
    session: AsyncSession, user: User, numbers: TransferNumbers
) -> TransferNumbers:
    session.add(
        TransferChoice(
            office_number=numbers.office,
            urgent_number=numbers.urgent,
            chosen_by=user.id,
        )
    )
    await session.commit()
    return numbers
