from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.platform.database import Base


class Sender(StrEnum):
    CUSTOMER = "customer"
    RECEPTIONIST = "receptionist"


class Conversation(Base):
    __tablename__ = "conversations"

    # A random ID, so nobody can guess the ID of another customer's conversation.
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Message(Base):
    """One message in a conversation. We never change it afterwards."""

    __tablename__ = "messages"

    # A normal number: 1, 2, 3. It also gives the order of the messages. Two messages
    # can have the same time, but never the same number.
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    sender: Mapped[Sender] = mapped_column(
        Enum(
            Sender,
            native_enum=False,
            length=30,
            values_callable=lambda senders: [sender.value for sender in senders],
        )
    )
    text: Mapped[str]
    # Which rules the receptionist used. So we can explain an old price later.
    rules_version: Mapped[int | None] = mapped_column(
        ForeignKey("policy_versions.number")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OwnerMessage(Base):
    """What a customer wants from a person. Somebody marks it as done."""

    __tablename__ = "owner_messages"
    __table_args__ = (
        CheckConstraint("(done_by IS NULL) = (done_at IS NULL)", name="complete_done"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    name: Mapped[str | None]
    contact: Mapped[str | None]  # a phone number or an email address
    text: Mapped[str]
    is_urgent: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Empty while a person still has to do something.
    done_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
