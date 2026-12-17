"""What Reconciliation needs from Payments. Payments (Person B) implements these."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True, slots=True)
class PaymentSummary:
    reference: str
    amount: Decimal  # bill amount, excluding PayLink's fee (the biller never sees the fee)
    state: str  # PaymentState value: "Completed", "Failed", "Unknown", ...
    biller_id: int
    payment_id: int | None = None


class PaymentReader(Protocol):
    def payments_for(self, biller_id: int, business_date: date) -> list[PaymentSummary]:
        """Payments of a biller created on ``business_date`` that reached the biller."""
        ...


class UnknownResolver(Protocol):
    def resolve_unknown(self, reference: str, completed: bool) -> None:
        """Move an Unknown payment to Completed (True) or Failed (False)."""
        ...
