"""Reconciliation endpoints for support staff (FR-26)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import NotFoundError
from app.modules.audit.service import AuditService
from app.modules.catalog.models import Biller
from app.modules.payments.api import get_payment_service
from app.modules.reconciliation.models import ReconciliationDifference, ReconciliationReport
from app.modules.reconciliation.payment_resolver import PaymentServiceResolver
from app.modules.reconciliation.service import ReconciliationService
from app.modules.reconciliation.sql_gateway import SqlPaymentGateway

DbSession = Annotated[Session, Depends(get_db)]
router = APIRouter(prefix="/api/v1/admin/reconciliation", tags=["Reconciliation"])


class ImportSettlementRequest(BaseModel):
    biller_code: str = Field(min_length=1, max_length=30)
    business_date: date
    csv: str = Field(min_length=1)
    who: str = Field(default="support", min_length=1, max_length=255)


class ReviewRequest(BaseModel):
    who: str = Field(default="support", min_length=1, max_length=255)


def _difference(d: ReconciliationDifference) -> dict[str, object]:
    return {
        "id": d.id,
        "type": d.difference_type,
        "payment_reference": d.payment_reference,
        "reviewed": d.reviewed,
        "reviewed_by": d.reviewed_by,
    }


def _report(db: Session, report: ReconciliationReport, resolved: int = 0) -> dict[str, object]:
    differences = db.scalars(
        select(ReconciliationDifference)
        .where(ReconciliationDifference.report_id == report.id)
        .order_by(ReconciliationDifference.id)
    ).all()
    return {
        "id": report.id,
        "settlement_file_id": report.settlement_file_id,
        "generated_at": report.generated_at.isoformat(),
        "resolved_unknown": resolved,
        "differences": [_difference(d) for d in differences],
    }


class _CountingResolver(PaymentServiceResolver):
    """Counts how many Unknown payments the file resolved, for the response."""

    resolved = 0

    def resolve_unknown(self, reference: str, completed: bool) -> None:
        self.resolved += 1
        super().resolve_unknown(reference, completed)


@router.post("/settlements", status_code=status.HTTP_201_CREATED)
def import_settlement(payload: ImportSettlementRequest, db: DbSession):
    biller = db.scalar(select(Biller).where(Biller.code == payload.biller_code.upper()))
    if biller is None:
        raise NotFoundError(f"Unknown biller {payload.biller_code!r}", code="BILLER_NOT_FOUND")
    resolver = _CountingResolver(get_payment_service(db))
    report = ReconciliationService(db, payments=SqlPaymentGateway(db), resolver=resolver).reconcile(
        biller_id=biller.id, business_date=payload.business_date, csv_text=payload.csv
    )
    AuditService(db).record(
        who=payload.who,
        why="Settlement file imported",
        action="RECONCILIATION_RUN",
        target_reference=f"RECON-{biller.code}-{payload.business_date.isoformat()}",
    )
    db.commit()
    return _report(db, report, resolver.resolved)


@router.get("/reports/{report_id}")
def get_report(report_id: int, db: DbSession):
    report = db.get(ReconciliationReport, report_id)
    if report is None:
        raise NotFoundError(f"Report {report_id} not found", code="REPORT_NOT_FOUND")
    return _report(db, report)


@router.post("/differences/{difference_id}/review")
def review_difference(difference_id: int, payload: ReviewRequest, db: DbSession):
    service = ReconciliationService(
        db, payments=SqlPaymentGateway(db), resolver=SqlPaymentGateway(db)
    )
    difference = service.mark_reviewed(difference_id, payload.who)
    AuditService(db).record(
        who=payload.who,
        why="Support reviewed a reconciliation difference",
        action="RECONCILIATION_REVIEW",
        target_reference=f"DIFFERENCE-{difference.id}",
    )
    db.commit()
    return _difference(difference)
