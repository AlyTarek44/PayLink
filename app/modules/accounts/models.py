"""SQLAlchemy ORM models for Accounts, Wallet, Ledger, Holds, TopUps, and Limits."""

from datetime import datetime
from decimal import Decimal
from enum import Enum

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, utc_now


class AccountType(str, Enum):
    CUSTOMER = "CUSTOMER"
    AGENT = "AGENT"
    PAYLINK = "PAYLINK"


class AccountStatus(str, Enum):
    ACTIVE = "ACTIVE"
    BLOCKED = "BLOCKED"


class VerificationLevel(str, Enum):
    BASIC = "BASIC"
    VERIFIED = "VERIFIED"


class StaffRole(str, Enum):
    ADMIN = "ADMIN"
    SUPPORT = "SUPPORT"


class LedgerEntryType(str, Enum):
    TOP_UP = "TOP_UP"
    HOLD = "HOLD"
    CHARGE = "CHARGE"
    RELEASE = "RELEASE"
    FEE_INCOME = "FEE_INCOME"
    COMMISSION = "COMMISSION"
    REFUND = "REFUND"


class BalanceType(str, Enum):
    AVAILABLE = "AVAILABLE"
    HELD = "HELD"


class HoldStatus(str, Enum):
    ACTIVE = "ACTIVE"
    CAPTURED = "CAPTURED"
    RELEASED = "RELEASED"


class TopUpMethod(str, Enum):
    SIMULATED_CARD = "SIMULATED_CARD"
    AGENT_CASH = "AGENT_CASH"


class Account(Base):
    """Single-table inheritance for Customer, Agent, and PayLinkAccount."""

    __tablename__ = "account"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    account_type: Mapped[str] = mapped_column(String(30), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True, unique=True)
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=AccountStatus.ACTIVE.value,
    )
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_level: Mapped[str | None] = mapped_column(String(30), nullable=True)
    shop_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    wallet: Mapped["Wallet | None"] = relationship(
        back_populates="account",
        uselist=False,
        cascade="all, delete-orphan",
    )


class StaffUser(Base):
    """PayLink staff member (ADMIN or SUPPORT)."""

    __tablename__ = "staff_user"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(30), nullable=False)


class Wallet(Base):
    """Account wallet — balances are always computed from ledger_entry rows."""

    __tablename__ = "wallet"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), nullable=False, unique=True)

    account: Mapped[Account] = relationship(back_populates="wallet")


class LedgerEntry(Base):
    """Immutable money-movement ledger entry linked 1:1 to an AuditRecord."""

    __tablename__ = "ledger_entry"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(ForeignKey("wallet.id"), nullable=False, index=True)
    audit_record_id: Mapped[int] = mapped_column(
        ForeignKey("audit_record.id"),
        nullable=False,
        unique=True,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(30), nullable=False)
    balance_type: Mapped[str] = mapped_column(String(30), nullable=False)
    reference: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


class Hold(Base):
    """Reserved wallet funds for an in-flight payment, keyed by payment_reference."""

    __tablename__ = "hold"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(ForeignKey("wallet.id"), nullable=False, index=True)
    payment_reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    payment_id: Mapped[int | None] = mapped_column(nullable=True, unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=HoldStatus.ACTIVE.value,
    )


class TopUp(Base):
    """Wallet top-up record (SIMULATED_CARD or AGENT_CASH)."""

    __tablename__ = "top_up"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(ForeignKey("wallet.id"), nullable=False, index=True)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("account.id"), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


class LimitPolicy(Base):
    """Configurable single-payment and daily limits per verification level."""

    __tablename__ = "limit_policy"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    verification_level: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    daily_limit: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    min_payment: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    max_payment: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)


class VelocityPolicy(Base):
    """Configurable velocity rule (default: >5 payments in 60s -> 10m block)."""

    __tablename__ = "velocity_policy"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    max_payments: Mapped[int] = mapped_column(Integer, nullable=False)
    window_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    block_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
