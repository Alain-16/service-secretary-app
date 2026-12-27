"""Database tables for the people who can log in."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class Role(StrEnum):
    """What kind of work a person does here. Each user has exactly one role.

    The list is in the code, not in a table, because our code decides what each
    role may do. A new role would do nothing until we write rules for it.
    """

    OWNER = "owner"
    ADMINISTRATOR = "administrator"
    DISPATCHER = "dispatcher"
    TECHNICIAN = "technician"
    BOOKKEEPER = "bookkeeper"
    READ_ONLY = "read_only"


class User(Base):
    """A staff member who can log in. Customers are stored elsewhere."""

    __tablename__ = "users"

    # A rule that PostgreSQL checks on every save: the email must be lowercase.
    # Without it, Ana@shop.ca and ana@shop.ca could become two accounts.
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        # Only an active administrator can be the approver, and only one person.
        CheckConstraint(
            "NOT is_approver OR (role = 'administrator' AND is_active)",
            name="approver_is_administrator",
        ),
        Index(
            "one_approver",
            "is_approver",
            unique=True,
            postgresql_where=text("is_approver"),
        ),
    )

    # Mapped[...] tells Python the type of the value, and SQLAlchemy uses it to
    # choose the column type. A UUID is a long random ID. Unlike 1, 2, 3, nobody
    # can guess the next one.
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    email: Mapped[str] = mapped_column(unique=True)
    full_name: Mapped[str]

    # Stored as normal text, such as "owner". values_callable tells SQLAlchemy
    # to store the value ("owner") and not the Python name ("OWNER").
    # server_default gives existing users the role that can do the least.
    role: Mapped[Role] = mapped_column(
        Enum(
            Role,
            native_enum=False,
            length=30,
            values_callable=lambda roles: [role.value for role in roles],
        ),
        server_default=Role.READ_ONLY.value,
    )

    # The password in scrambled form, never the password itself. "| None" means
    # it can be empty, for people who only use Google to log in.
    password_hash: Mapped[str | None]

    # When someone leaves the company we switch this off instead of deleting the
    # user, so the history of what they did stays complete.
    is_active: Mapped[bool] = mapped_column(default=True)

    # The one administrator that the owner chose to approve waiting actions.
    is_approver: Mapped[bool] = mapped_column(default=False, server_default="false")

    # timezone=True stores an exact moment, not just a clock reading.
    # server_default=func.now() lets PostgreSQL fill in the time by itself.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # How many wrong passwords in a row, and until when password login is
    # blocked. server_default gives the users you already have a value too.
    failed_login_count: Mapped[int] = mapped_column(default=0, server_default="0")
    login_locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    google_account_id: Mapped[str | None] = mapped_column(unique=True)

    @property
    def may_approve(self) -> bool:
        """May this person decide about actions that wait for approval?"""
        return self.role is Role.OWNER or self.is_approver


class UserLogin(Base):
    """One logged-in browser. Deleting the row logs that browser out."""

    __tablename__ = "user_logins"

    # We store the secret code from the cookie in scrambled form. Someone who
    # steals the database cannot use it to log in.
    token_hash: Mapped[str] = mapped_column(primary_key=True)

    # A foreign key: PostgreSQL checks that this user really exists. The index
    # makes it fast to find all the logins of one person.
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PasswordLink(Base):
    """A secret link that lets one person choose a new password, once."""

    __tablename__ = "password_links"

    # Scrambled, for the same reason as in UserLogin.
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
