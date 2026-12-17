"""SQL adapter: read-only view of the ``payment`` table for Reconciliation.

Changing a payment (Unknown -> Completed/Failed) is never done here: that goes through
``PaymentServiceResolver``, because only PaymentService may move money and state.
"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.orm import Session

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
