from datetime import datetime
from decimal import Decimal
from typing import Protocol

from app.modules.payments.domain.payment import Payment, PaymentState


class DuplicatePaymentError(Exception):
    """Raised when a payment reference is already stored (another request claimed it first)."""

    def __init__(self, payment_reference: str) -> None:
        super().__init__(f"Payment reference '{payment_reference}' already exists")
        self.payment_reference = payment_reference


class PaymentRepository(Protocol):
    """Storage operations used by PaymentService."""

    def create(self, payment: Payment) -> None:
        """Store a new payment; raise DuplicatePaymentError if its reference already exists."""
        ...

    def save(self, payment: Payment) -> None:
        """Save or update a payment."""
        ...

    def get_by_reference(self, payment_reference: str) -> Payment | None:
        """Look up a payment by its reference."""
        ...

    def spent_today(self, customer_id: int, now: datetime) -> Decimal:
        """Total amount spent or held today for a customer."""
        ...

    def recent_attempts(self, customer_id: int, window_seconds: int, now: datetime) -> int:
        """Count payment attempts before the current one within window_seconds."""
        ...


class InMemoryPaymentRepository:
    """In-memory implementation of PaymentRepository for fast tests."""

    def __init__(self) -> None:
        self._payments: dict[str, Payment] = {}
        self._attempt_times: dict[int, list[datetime]] = {}

    def create(self, payment: Payment) -> None:
        if payment.reference in self._payments:
            raise DuplicatePaymentError(payment.reference)
        self._payments[payment.reference] = payment

    def save(self, payment: Payment) -> None:
        self._payments[payment.reference] = payment

    def get_by_reference(self, payment_reference: str) -> Payment | None:
        return self._payments.get(payment_reference)

    def record_attempt(self, customer_id: int, at: datetime) -> None:
        self._attempt_times.setdefault(customer_id, []).append(at)

    def spent_today(self, customer_id: int, now: datetime) -> Decimal:
        total = Decimal("0")
        for payment in self._payments.values():
            if payment.customer_id != customer_id:
                continue
            if payment.state in {
                PaymentState.COMPLETED,
                PaymentState.FUNDS_HELD,
                PaymentState.SENT_TO_BILLER,
                PaymentState.UNKNOWN,
            }:
                total += payment.amount + payment.fee
        return total

    def recent_attempts(self, customer_id: int, window_seconds: int, now: datetime) -> int:
        attempts = self._attempt_times.get(customer_id, [])
        return sum(1 for ts in attempts if 0 <= (now - ts).total_seconds() <= window_seconds)
