"""SQLAlchemy ORM model for audit_record matching er-diagram.puml."""

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, utc_now


class AuditRecord(Base):
    """Immutable audit log entry for money movements and staff/admin actions."""

    __tablename__ = "audit_record"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    staff_user_id: Mapped[int | None] = mapped_column(nullable=True, index=True)
    who: Mapped[str] = mapped_column(String(255), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    why: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[str] = mapped_column(String(255), nullable=False)
    target_reference: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
