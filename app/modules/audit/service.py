"""AuditService for recording and verifying 100% audit coverage (FR-25, NFR-5)."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import utc_now
from app.core.errors import ValidationError
from app.modules.audit.models import AuditRecord


@dataclass(frozen=True, slots=True)
class AuditCheckReport:
    """Result of verifying NFR-5: 100% of money movements have valid audit records."""

    total_ledger_entries: int
    audited_ledger_entries: int
    missing_or_invalid_ids: tuple[int, ...]

    @property
    def compliant(self) -> bool:
        """True when every ledger entry has a complete audit record."""
        return len(self.missing_or_invalid_ids) == 0


class AuditService:
    """Writes immutable audit records in the caller's DB session and checks NFR-5."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(
        self,
        *,
        who: str,
        why: str,
        action: str,
        target_reference: str,
        staff_user_id: int | None = None,
    ) -> AuditRecord:
        """Create and flush an immutable audit record in the current transaction."""
        clean_who = who.strip()
        clean_why = why.strip()
        clean_action = action.strip()
        clean_target = target_reference.strip()
        if not clean_who or not clean_why or not clean_action or not clean_target:
            raise ValidationError("AuditRecord requires non-empty who, why, action, and target")

        entry = AuditRecord(
            staff_user_id=staff_user_id,
            who=clean_who,
            occurred_at=utc_now(),
            why=clean_why,
            action=clean_action,
            target_reference=clean_target,
        )
        self._session.add(entry)
        self._session.flush()
        return entry

    def list_records(self, limit: int = 100) -> list[AuditRecord]:
        """List recent audit records, newest first."""
        stmt = select(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit)
        return list(self._session.scalars(stmt))

    def verify_money_movement_audit(self) -> AuditCheckReport:
        """Verify NFR-5: 100% of ledger entries have a valid audit record (who, when, why)."""
        from app.modules.accounts.models import LedgerEntry

        entries = list(self._session.scalars(select(LedgerEntry).order_by(LedgerEntry.id.asc())))
        invalid_ids: list[int] = []
        for entry in entries:
            audit = self._session.get(AuditRecord, entry.audit_record_id)
            if (
                audit is None
                or not audit.who.strip()
                or audit.occurred_at is None
                or not audit.why.strip()
            ):
                invalid_ids.append(entry.id)

        total = len(entries)
        return AuditCheckReport(
            total_ledger_entries=total,
            audited_ledger_entries=total - len(invalid_ids),
            missing_or_invalid_ids=tuple(invalid_ids),
        )
