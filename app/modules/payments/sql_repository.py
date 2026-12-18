"""SQLAlchemy implementations of PaymentRepository and idempotency storage."""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import ConflictError
from app.modules.payments.domain.payment import Payment, PaymentState, PaymentStateChange
from app.modules.payments.models import (
    IdempotencyRecord,
    PaymentRecord,
    PaymentStateHistoryRecord,
)

ACTIVE_SPEND_STATES = {
    PaymentState.COMPLETED,
    PaymentState.FUNDS_HELD,
    PaymentState.SENT_TO_BILLER,
    PaymentState.UNKNOWN,
}


def _to_domain_payment(record: PaymentRecord) -> Payment:
    history = [
        PaymentStateChange(
            from_state=PaymentState(item.from_state) if item.from_state else None,
            to_state=PaymentState(item.to_state),
            reason=item.reason,
        )
        for item in record.history
    ]
    return Payment(
        reference=record.reference,
        customer_id=record.customer_id,
        amount=Decimal(str(record.amount)),
        fee=Decimal(str(record.fee)),
        state=PaymentState(record.state),
        history=history,
    )


class SqlPaymentRepository:
    """SQLAlchemy-backed repository for payments."""

    def __init__(
        self,
        db: Session,
        *,
        service_id: int | Callable[[], int] = 1,
        agent_id: int | None = None,
    ) -> None:
        """``service_id`` is a fixed id, or a function called when a payment is first saved."""
        self._db = db
        self._service_id = service_id
        self._agent_id = agent_id
        self._attempt_times: dict[int, list[datetime]] = {}

    def save(self, payment: Payment) -> None:
        stmt = (
            select(PaymentRecord)
            .options(selectinload(PaymentRecord.history))
            .where(PaymentRecord.reference == payment.reference)
        )
        record = self._db.scalar(stmt)
        rejection_reason = (
            payment.history[-1].reason
            if payment.state == PaymentState.REJECTED and payment.history
            else None
        )
        failure_reason = (
            payment.history[-1].reason
            if payment.state == PaymentState.FAILED and payment.history
            else None
        )

        if record is None:
            record = PaymentRecord(
                reference=payment.reference,
                customer_id=payment.customer_id,
                agent_id=self._agent_id,
                service_id=self._service_id() if callable(self._service_id) else self._service_id,
                amount=payment.amount,
                fee=payment.fee,
                state=payment.state.value,
                rejection_reason=rejection_reason,
                failure_reason=failure_reason,
                history=[
                    PaymentStateHistoryRecord(
                        from_state=change.from_state.value if change.from_state else None,
                        to_state=change.to_state.value,
                        reason=change.reason,
                    )
                    for change in payment.history
                ],
            )
            self._db.add(record)
        else:
            record.state = payment.state.value
            if rejection_reason is not None:
                record.rejection_reason = rejection_reason
            if failure_reason is not None:
                record.failure_reason = failure_reason
            existing_count = len(record.history)
            for change in payment.history[existing_count:]:
                record.history.append(
                    PaymentStateHistoryRecord(
                        from_state=change.from_state.value if change.from_state else None,
                        to_state=change.to_state.value,
                        reason=change.reason,
                    )
                )
        self._db.flush()

    def get_by_reference(self, payment_reference: str) -> Payment | None:
        stmt = (
            select(PaymentRecord)
            .options(selectinload(PaymentRecord.history))
            .where(PaymentRecord.reference == payment_reference)
        )
        record = self._db.scalar(stmt)
        if record is None:
            return None
        return _to_domain_payment(record)

    def record_attempt(self, customer_id: int, at: datetime) -> None:
        self._attempt_times.setdefault(customer_id, []).append(at)

    def spent_today(self, customer_id: int, now: datetime) -> Decimal:
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if day_start.tzinfo is not None:
            day_start = day_start.replace(tzinfo=None)
        stmt = select(PaymentRecord).where(
            PaymentRecord.customer_id == customer_id,
            PaymentRecord.created_at >= day_start,
        )
        rows = self._db.scalars(stmt).all()
        total = Decimal("0")
        for row in rows:
            if PaymentState(row.state) in ACTIVE_SPEND_STATES:
                total += Decimal(str(row.amount))
        return total

    def recent_attempts(self, customer_id: int, window_seconds: int, now: datetime) -> int:
        window_start = now - timedelta(seconds=window_seconds)
        attempts = self._attempt_times.get(customer_id, [])
        return sum(1 for ts in attempts if window_start <= ts <= now)


class SqlIdempotencyStore:
    """SQLAlchemy-backed idempotency store linked to PaymentRecord."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get(self, idempotency_key: str, request_hash: str) -> str | None:
        stmt = select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
        record = self._db.scalar(stmt)
        if record is None:
            return None
        if record.request_hash != request_hash:
            raise ConflictError(
                f"Idempotency key '{idempotency_key}' was already used with a different request"
            )
        payment_ref = self._db.scalar(
            select(PaymentRecord.reference).where(PaymentRecord.id == record.payment_id)
        )
        return payment_ref

    def save(self, idempotency_key: str, request_hash: str, payment_reference: str) -> None:
        payment_stmt = select(PaymentRecord).where(PaymentRecord.reference == payment_reference)
        payment_row = self._db.scalar(payment_stmt)
        if payment_row is None:
            raise KeyError(f"Unknown payment reference '{payment_reference}'")

        stmt = select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
        record = self._db.scalar(stmt)
        if record is None:
            self._db.add(
                IdempotencyRecord(
                    payment_id=payment_row.id,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
            )
        else:
            record.request_hash = request_hash
        self._db.flush()
