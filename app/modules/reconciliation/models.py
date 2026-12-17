"""ORM models for Reconciliation: settlement_file, settlement_record, report, difference."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DifferenceType(str, Enum):
    FAILED_BUT_IN_FILE = "FAILED_BUT_IN_FILE"  # hard case 7
    COMPLETED_BUT_MISSING = "COMPLETED_BUT_MISSING"
    NOT_FOUND_IN_PAYLINK = "NOT_FOUND_IN_PAYLINK"
    AMOUNT_MISMATCH = "AMOUNT_MISMATCH"


class SettlementFile(Base):
    __tablename__ = "settlement_file"
    __table_args__ = (
        UniqueConstraint("biller_id", "business_date", name="uq_settlement_file_day"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    biller_id: Mapped[int] = mapped_column(ForeignKey("biller.id"), nullable=False)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SettlementRecord(Base):
    __tablename__ = "settlement_record"
    __table_args__ = (
        UniqueConstraint("settlement_file_id", "reference", name="uq_settlement_record_ref"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    settlement_file_id: Mapped[int] = mapped_column(
        ForeignKey("settlement_file.id"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)


class ReconciliationReport(Base):
    __tablename__ = "reconciliation_report"
    __table_args__ = (UniqueConstraint("settlement_file_id", name="uq_report_settlement_file_id"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    settlement_file_id: Mapped[int] = mapped_column(
        ForeignKey("settlement_file.id"), nullable=False
    )
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ReconciliationDifference(Base):
    __tablename__ = "reconciliation_difference"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reconciliation_report.id"), nullable=False)
    # FK to payment.id exists in the migration; Reconciliation does not import Payments' model.
    payment_id: Mapped[int | None] = mapped_column(nullable=True)
    settlement_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("settlement_record.id"), nullable=True
    )
    payment_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    difference_type: Mapped[str] = mapped_column(String(30), nullable=False)
    reviewed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
