"""ReconciliationService: compare a biller's settlement file with PayLink's payments (FR-26)."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import utc_now
from app.core.errors import NotFoundError
from app.modules.reconciliation.models import (
    DifferenceType,
    ReconciliationDifference,
    ReconciliationReport,
    SettlementFile,
    SettlementRecord,
)
from app.modules.reconciliation.parser import parse_settlement_csv
from app.modules.reconciliation.ports import PaymentReader, PaymentSummary, UnknownResolver

COMPLETED = "Completed"
# Payments ends a refused payment as Failed then Refunded; a Rejected one never reached the biller.
FAILED_STATES = {"Failed", "Refunded", "Rejected"}
UNKNOWN = "Unknown"


class ReconciliationService:
    def __init__(
        self, session: Session, payments: PaymentReader, resolver: UnknownResolver
    ) -> None:
        self._session = session
        self._payments = payments
        self._resolver = resolver

    def reconcile(
        self, *, biller_id: int, business_date: date, csv_text: str
    ) -> ReconciliationReport:
        """Import a settlement file and produce its report. Idempotent per biller and day."""
        existing = self._session.scalar(
            select(SettlementFile).where(
                SettlementFile.biller_id == biller_id,
                SettlementFile.business_date == business_date,
            )
        )
        if existing is not None:
            return self._session.scalars(
                select(ReconciliationReport).where(
                    ReconciliationReport.settlement_file_id == existing.id
                )
            ).one()

        rows = parse_settlement_csv(csv_text)
        file = SettlementFile(
            biller_id=biller_id, business_date=business_date, received_at=utc_now()
        )
        self._session.add(file)
        self._session.flush()
        records = {}
        for row in rows:
            record = SettlementRecord(
                settlement_file_id=file.id, reference=row.payment_reference, amount=row.amount
            )
            self._session.add(record)
            records[row.payment_reference] = record
        self._session.flush()

        report = ReconciliationReport(settlement_file_id=file.id, generated_at=utc_now())
        self._session.add(report)
        self._session.flush()

        payments = {p.reference: p for p in self._payments.payments_for(biller_id, business_date)}
        for reference, record in records.items():
            self._compare_listed(report, payments.get(reference), reference, record)
        for reference, payment in payments.items():
            if reference not in records:
                self._compare_missing(report, payment)
        self._session.flush()
        return report

    def mark_reviewed(self, difference_id: int, by: str) -> ReconciliationDifference:
        difference = self._session.get(ReconciliationDifference, difference_id)
        if difference is None:
            raise NotFoundError(
                f"Difference {difference_id} not found", code="DIFFERENCE_NOT_FOUND"
            )
        difference.reviewed = True
        difference.reviewed_by = by
        self._session.flush()
        return difference

    # ---- rules ------------------------------------------------------------------------
    def _compare_listed(
        self,
        report: ReconciliationReport,
        payment: PaymentSummary | None,
        reference: str,
        record: SettlementRecord,
    ) -> None:
        if payment is None:
            self._flag(report, DifferenceType.NOT_FOUND_IN_PAYLINK, reference, record=record)
        elif payment.state in FAILED_STATES:
            # Hard case 7: PayLink says Failed but the biller settled it. Support decides.
            self._flag(report, DifferenceType.FAILED_BUT_IN_FILE, reference, payment, record)
        elif payment.amount != record.amount:
            self._flag(report, DifferenceType.AMOUNT_MISMATCH, reference, payment, record)
        elif payment.state == UNKNOWN:
            self._resolver.resolve_unknown(reference, completed=True)

    def _compare_missing(self, report: ReconciliationReport, payment: PaymentSummary) -> None:
        if payment.state == COMPLETED:
            self._flag(report, DifferenceType.COMPLETED_BUT_MISSING, payment.reference, payment)
        elif payment.state == UNKNOWN:
            self._resolver.resolve_unknown(payment.reference, completed=False)

    def _flag(
        self,
        report: ReconciliationReport,
        kind: DifferenceType,
        reference: str,
        payment: PaymentSummary | None = None,
        record: SettlementRecord | None = None,
    ) -> None:
        self._session.add(
            ReconciliationDifference(
                report_id=report.id,
                payment_id=payment.payment_id if payment else None,
                settlement_record_id=record.id if record else None,
                payment_reference=reference,
                difference_type=kind.value,
                reviewed=False,
            )
        )
