"""SQLAlchemy implementations of PaymentRepository and idempotency storage."""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.errors import ConflictError
from app.modules.payments.domain.payment import Payment, PaymentState, PaymentStateChange
from app.modules.payments.models import (
    IdempotencyRecord,
    PaymentRecord,
    PaymentStateHistoryRecord,
)
from app.modules.payments.repository import DuplicatePaymentError

ACTIVE_SPEND_STATES = {
    PaymentState.COMPLETED,
    PaymentState.FUNDS_HELD,
    PaymentState.SENT_TO_BILLER,
    PaymentState.UNKNOWN,
}


def _normalize_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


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

    def _reference_exists(self, payment_reference: str) -> bool:
        stmt = select(PaymentRecord.id).where(PaymentRecord.reference == payment_reference)
        return self._db.scalar(stmt) is not None

    def _insert(
        self,
        payment: Payment,
        rejection_reason: str | None = None,
        failure_reason: str | None = None,
    ) -> None:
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

    def create(self, payment: Payment) -> None:
        """Insert a new payment row, or raise DuplicatePaymentError (hard case 1).

        The unique index on ``payment.reference`` is the lock: when two identical requests run
        at the same time on Postgres, the second INSERT waits for the first transaction, then
        fails with IntegrityError. This is the first write of the payment transaction, so the
        rollback only discards this INSERT, and the caller can then read the winner's result.
        """
        if self._reference_exists(payment.reference):
            raise DuplicatePaymentError(payment.reference)
        try:
            self._insert(payment)
            self._db.flush()
        except IntegrityError as exc:
            self._db.rollback()
            raise DuplicatePaymentError(payment.reference) from exc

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
            self._insert(payment, rejection_reason, failure_reason)
        else:
            record.state = payment.state.value
            if self._agent_id is not None and record.agent_id is None:
                record.agent_id = self._agent_id
            resolved_service_id = (
                self._service_id() if callable(self._service_id) else self._service_id
            )
            if resolved_service_id != 1 and record.service_id == 1:
                record.service_id = resolved_service_id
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
        """Attempts are derived from persisted PaymentRecord rows in SQL."""
        return None

    def spent_today(self, customer_id: int, now: datetime) -> Decimal:
        day_start = _normalize_utc(now.replace(hour=0, minute=0, second=0, microsecond=0))
        stmt = select(PaymentRecord).where(
            PaymentRecord.customer_id == customer_id,
            PaymentRecord.created_at >= day_start,
        )
        rows = self._db.scalars(stmt).all()
        total = Decimal("0")
        for row in rows:
            if PaymentState(row.state) in ACTIVE_SPEND_STATES:
                total += Decimal(str(row.amount)) + Decimal(str(row.fee))
        return total

    def recent_attempts(self, customer_id: int, window_seconds: int, now: datetime) -> int:
        window_start = _normalize_utc(now - timedelta(seconds=window_seconds))
        now_norm = _normalize_utc(now)
        stmt = select(PaymentRecord.created_at).where(
            PaymentRecord.customer_id == customer_id,
            PaymentRecord.created_at >= window_start,
            PaymentRecord.created_at <= now_norm,
        )
        return len(self._db.scalars(stmt).all())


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
                f"Idempotency key '{idempotency_key}' was already used " "with a different request"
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

        from sqlalchemy.exc import IntegrityError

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
            try:
                self._db.flush()
            except IntegrityError:
                self._db.rollback()
                existing = self._db.scalar(stmt)
                if existing is not None and existing.request_hash != request_hash:
                    msg = (
                        f"Idempotency key '{idempotency_key}' "
                        "was already used with a different request"
                    )
                    raise ConflictError(msg) from None
        else:
            if record.request_hash != request_hash:
                raise ConflictError(
                    f"Idempotency key '{idempotency_key}' was already used with a different request"
                )
            self._db.flush()
