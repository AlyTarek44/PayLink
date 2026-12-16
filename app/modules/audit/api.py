"""FastAPI REST endpoints for Audit log listing and NFR-5 verification."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.audit.service import AuditService

DbSession = Annotated[Session, Depends(get_db)]

router = APIRouter(prefix="/api/v1/audit", tags=["Audit"])


@router.get("/records")
def list_audit_records(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    """List recent audit records, newest first (FR-25)."""
    service = AuditService(db)
    return {
        "items": [
            {
                "id": r.id,
                "staff_user_id": r.staff_user_id,
                "who": r.who,
                "occurred_at": r.occurred_at.isoformat(),
                "why": r.why,
                "action": r.action,
                "target_reference": r.target_reference,
            }
            for r in service.list_records(limit=limit)
        ]
    }


@router.get("/verify")
def verify_audit_compliance(db: DbSession):
    """Verify NFR-5: 100% of money movements have an audit record with who, when, and why."""
    service = AuditService(db)
    report = service.verify_money_movement_audit()
    return {
        "compliant": report.compliant,
        "total_ledger_entries": report.total_ledger_entries,
        "audited_ledger_entries": report.audited_ledger_entries,
        "missing_or_invalid_ids": list(report.missing_or_invalid_ids),
    }
