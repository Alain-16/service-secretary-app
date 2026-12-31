from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class Team(Base):
    """People who go to a customer together. One technician is also a team.

    Their visits are only in their calendar, and never in our database.
    """

    __tablename__ = "teams"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(unique=True)
    # Two teams with one calendar would block each other's time.
    calendar_id: Mapped[str] = mapped_column(unique=True)
    added_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class BookingChoice(Base):
    """How the owner wants visits to be planned. The newest row is used."""

    __tablename__ = "booking_choices"

    id: Mapped[int] = mapped_column(primary_key=True)
    visit_minutes: Mapped[int]
    service_minutes: Mapped[dict[str, int]] = mapped_column(JSONB)
    window_minutes: Mapped[int]
    notice_hours: Mapped[int]
    days_ahead: Mapped[int]
    chosen_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    chosen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
