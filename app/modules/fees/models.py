"""SQLAlchemy ORM models for Fees and Commissions matching er-diagram.puml."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, utc_now


class FeeRule(Base):
    """Single-table fee rule configuration (FIXED, PERCENTAGE, TIERED)."""

    __tablename__ = "fee_rule"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    rule_type: Mapped[str] = mapped_column(String(30), nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    fixed_fee: Mapped[Decimal | None] = mapped_column(Numeric(19, 2), nullable=True)
    rate: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)
    minimum_fee: Mapped[Decimal | None] = mapped_column(Numeric(19, 2), nullable=True)

    tiers: Mapped[list["FeeTier"]] = relationship(
        back_populates="fee_rule",
        cascade="all, delete-orphan",
        order_by="FeeTier.up_to_amount.asc().nullslast()",
    )


class FeeTier(Base):
    """Tier definition belonging to a TIERED fee rule."""

    __tablename__ = "fee_tier"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    fee_rule_id: Mapped[int] = mapped_column(ForeignKey("fee_rule.id"), nullable=False)
    up_to_amount: Mapped[Decimal | None] = mapped_column(Numeric(19, 2), nullable=True)
    fee: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)

    fee_rule: Mapped[FeeRule] = relationship(back_populates="tiers")


class Promotion(Base):
    """Zero-fee promotion period for a specific biller."""

    __tablename__ = "promotion"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    biller_id: Mapped[int] = mapped_column(nullable=False, index=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    def is_active(self, on_date: date) -> bool:
        """Return True if on_date falls within the inclusive promotion window."""
        return self.start_date <= on_date <= self.end_date


class CommissionRule(Base):
    """Configured agent commission rate (e.g. 0.4000 for 40%)."""

    __tablename__ = "commission_rule"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    rate: Mapped[Decimal] = mapped_column(Numeric(7, 4), nullable=False)


class Commission(Base):
    """Record of an agent commission credited on a completed payment."""

    __tablename__ = "commission"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    payment_id: Mapped[int] = mapped_column(nullable=False, unique=True)
    agent_id: Mapped[int] = mapped_column(nullable=False, index=True)
    commission_rule_id: Mapped[int] = mapped_column(
        ForeignKey("commission_rule.id"),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    credited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
