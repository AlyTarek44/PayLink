"""ORM models for the biller catalog: biller, biller_service, input_field."""

from decimal import Decimal

from sqlalchemy import Boolean, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

ACTIVE = "ACTIVE"
DISABLED = "DISABLED"


class Biller(Base):
    __tablename__ = "biller"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=ACTIVE)

    services: Mapped[list["BillerServiceRow"]] = relationship(
        back_populates="biller", cascade="all, delete-orphan", order_by="BillerServiceRow.id"
    )


class BillerServiceRow(Base):
    """A payable service of a biller (named ``biller_service`` in the database)."""

    __tablename__ = "biller_service"
    __table_args__ = (UniqueConstraint("biller_id", "name", name="uq_biller_service_name"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    biller_id: Mapped[int] = mapped_column(ForeignKey("biller.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    min_amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    max_amount: Mapped[Decimal] = mapped_column(Numeric(19, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=ACTIVE)

    biller: Mapped[Biller] = relationship(back_populates="services")
    input_fields: Mapped[list["InputField"]] = relationship(
        back_populates="service", cascade="all, delete-orphan", order_by="InputField.id"
    )


class InputField(Base):
    __tablename__ = "input_field"
    __table_args__ = (UniqueConstraint("service_id", "name", name="uq_input_field_name"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("biller_service.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    field_type: Mapped[str] = mapped_column(String(30), nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    service: Mapped[BillerServiceRow] = relationship(back_populates="input_fields")
