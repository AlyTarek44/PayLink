"""SQL adapter: reads the ``payment`` table and resolves Unknown payments.

Reconciliation must not import Payments' code (Person B owns it), so it talks to the table
through two small ports. ``resolve_unknown`` keeps the payment history consistent by writing a
``payment_state_change`` row; Person B can later replace this adapter with a call into
``PaymentService`` without touching ReconciliationService.
"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.orm import Session

from app.core.database import utc_now
from app.modules.reconciliation.ports import PaymentSummary

_PAYMENTS_FOR_DAY = text(
    """
    SELECT p.id, p.reference, p.amount, p.state, s.biller_id
    FROM payment p JOIN biller_service s ON s.id = p.service_id
    WHERE s.biller_id = :biller_id AND p.created_at >= :start AND p.created_at < :end
    ORDER BY p.id
    """
).bindparams(
    bindparam("start", type_=DateTime(timezone=True)),
    bindparam("end", type_=DateTime(timezone=True)),
)


class SqlPaymentGateway:
    def __init__(self, session: Session) -> None:
        self._session = session

    def payments_for(self, biller_id: int, business_date: date) -> list[PaymentSummary]:
        start = datetime.combine(business_date, time.min, tzinfo=timezone.utc)
        rows = self._session.execute(
            _PAYMENTS_FOR_DAY,
            {"biller_id": biller_id, "start": start, "end": start + timedelta(days=1)},
        )
        return [
            PaymentSummary(
                reference=row.reference,
                amount=Decimal(str(row.amount)).quantize(Decimal("0.01")),
                state=row.state,
                biller_id=row.biller_id,
                payment_id=row.id,
            )
            for row in rows
        ]

    def resolve_unknown(self, reference: str, completed: bool) -> None:
        new_state = "Completed" if completed else "Failed"
        row = self._session.execute(
            text("SELECT id, state FROM payment WHERE reference = :ref"), {"ref": reference}
        ).one_or_none()
        if row is None or row.state != "Unknown":
            return  # already resolved elsewhere; never overwrite another state
        self._session.execute(
            text("UPDATE payment SET state = :state WHERE id = :id"),
            {"state": new_state, "id": row.id},
        )
        reason = (
            "Reconciliation: settlement file confirms the payment"
            if completed
            else "Reconciliation: settlement file does not list the payment"
        )
        self._session.execute(
            text(
                "INSERT INTO payment_state_change (payment_id, from_state, to_state, reason, "
                "changed_at) VALUES (:id, 'Unknown', :state, :reason, :at)"
            ).bindparams(bindparam("at", type_=DateTime(timezone=True))),
            {"id": row.id, "state": new_state, "reason": reason, "at": utc_now()},
        )
