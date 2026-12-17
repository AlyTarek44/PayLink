from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum


class RejectionReason(str, Enum):
    ACCOUNT_BLOCKED = "ACCOUNT_BLOCKED"
    BELOW_MINIMUM = "BELOW_MINIMUM"
    ABOVE_MAXIMUM = "ABOVE_MAXIMUM"
    DAILY_LIMIT_EXCEEDED = "DAILY_LIMIT_EXCEEDED"
    VELOCITY_EXCEEDED = "VELOCITY_EXCEEDED"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"


@dataclass(frozen=True, slots=True)
class FraudContext:
    customer_id: int
    amount: Decimal
    total: Decimal
    is_blocked: bool
    min_payment: Decimal
    max_payment: Decimal
    daily_limit: Decimal
    spent_today: Decimal
    recent_attempts: int
    max_payments: int


@dataclass(frozen=True, slots=True)
class Hold:
    """Opaque wallet hold returned after reserving funds."""

    payment_reference: str
    amount: Decimal


class BillerResult(Enum):
    CONFIRMED = "confirmed"
    REFUSED = "refused"
    ACCEPTED = "accepted"
    NO_ANSWER = "no_answer"


@dataclass(frozen=True, slots=True)
class BillerResponse:
    result: BillerResult
    biller_txn_id: str | None = None
    error_code: str | None = None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class BillInquiry:
    id: int
    customer_id: int
    service_id: int
    input_values: dict[str, str]
    amount_due: Decimal
    fee: Decimal
    total: Decimal
    inquired_at: datetime


@dataclass(frozen=True, slots=True)
class BillerRequest:
    payment_reference: str  # TODO: confirm with owner
    amount: Decimal  # TODO: confirm with owner


@dataclass(frozen=True, slots=True)
class BillerService:
    service_id: int  # TODO: confirm with owner
    service_code: str  # TODO: confirm with owner
