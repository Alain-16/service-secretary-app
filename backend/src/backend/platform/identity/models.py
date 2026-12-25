from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class User(Base):
    """A staff member who can log in. Customers are stored elsewhere."""

    __tablename__ = "users"

    # A rule that PostgreSQL checks on every save: the email must be lowercase.
    # Without it, Ana@shop.ca and ana@shop.ca could become two accounts.
    __table_args__ = (CheckConstraint("email = lower(email)", name="email_lowercase"),)

    # Mapped[...] tells Python the type of the value, and SQLAlchemy uses it to
    # choose the column type. A UUID is a long random ID. Unlike 1, 2, 3, nobody
    # can guess the next one.
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    email: Mapped[str] = mapped_column(unique=True)
    full_name: Mapped[str]

    # The password in scrambled form, never the password itself. "| None" means
    # it can be empty, for people who only use Google to log in.
    password_hash: Mapped[str | None]

    # When someone leaves the company we switch this off instead of deleting the
    # user, so the history of what they did stays complete.
    is_active: Mapped[bool] = mapped_column(default=True)

    # timezone=True stores an exact moment, not just a clock reading.
    # server_default=func.now() lets PostgreSQL fill in the time by itself.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )