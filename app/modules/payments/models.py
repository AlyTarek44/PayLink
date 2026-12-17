"""SQLAlchemy ORM models aligned with the PayLink ER diagram and migrations."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import CHAR, BigInteger, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, utc_now

ID = BigInteger().with_variant(Integer(), "sqlite")


class PaymentRecord(Base):
    __tablename__ = "payment"

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ID, nullable=False, index=True)
    agent_id: Mapped[int | None] = mapped_column(ID, nullable=True)
    service_id: Mapped[int] = mapped_column(ID, nullable=False, default=1)
    inquiry_id: Mapped[int | None] = mapped_column(ID, nullable=True, unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    fee: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    state: Mapped[str] = mapped_column(String(30), nullable=False)
    rejection_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    history: Mapped[list["PaymentStateHistoryRecord"]] = relationship(
        back_populates="payment",
        cascade="all, delete-orphan",
        order_by="PaymentStateHistoryRecord.id",
    )
    idempotency: Mapped["IdempotencyRecord | None"] = relationship(
        back_populates="payment",
        uselist=False,
    )


class PaymentStateHistoryRecord(Base):
    __tablename__ = "payment_state_change"

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(
        ID, ForeignKey("payment.id"), nullable=False, index=True
    )
    from_state: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_state: Mapped[str] = mapped_column(String(30), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    payment: Mapped[PaymentRecord] = relationship(back_populates="history")


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_record"

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(
        ID, ForeignKey("payment.id"), nullable=False, unique=True
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    request_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    payment: Mapped[PaymentRecord] = relationship(back_populates="idempotency")
