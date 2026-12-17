"""ORM models for Notifications: message_template and notification."""

from sqlalchemy import ForeignKey, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

SMS = "SMS"
EMAIL = "EMAIL"
PUSH = "PUSH"

PENDING = "PENDING"
SENT = "SENT"
UNDELIVERED = "UNDELIVERED"


class MessageTemplate(Base):
    """Optional per-event, per-channel template that overrides the built-in text."""

    __tablename__ = "message_template"
    __table_args__ = (
        UniqueConstraint("event", "channel", name="uq_message_template_event_channel"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event: Mapped[str] = mapped_column(String(30), nullable=False)
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)


class Notification(Base):
    __tablename__ = "notification"
    __table_args__ = (
        UniqueConstraint("event_id", "channel", name="uq_notification_event_channel"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), nullable=False)
    # FK to payment.id exists in the migration; no ORM ForeignKey here because the payment
    # model belongs to Payments (Person B) and Notifications must not import it.
    payment_id: Mapped[int | None] = mapped_column(nullable=True)
    template_id: Mapped[int | None] = mapped_column(
        ForeignKey("message_template.id"), nullable=True
    )
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event: Mapped[str] = mapped_column(String(30), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=PENDING, index=True)
    retry_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
