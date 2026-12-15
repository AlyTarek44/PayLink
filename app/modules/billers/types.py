from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class BillerResult(str, Enum):
    CONFIRMED = "CONFIRMED"
    REFUSED = "REFUSED"
    ACCEPTED = "ACCEPTED"
    NO_ANSWER = "NO_ANSWER"


@dataclass(frozen=True)
class BillerResponse:
    result: BillerResult
    biller_txn_id: str | None = None
    error_code: str | None = None
    failure_reason: str | None = None


@dataclass(frozen=True)
class BillerRequest:
    payment_reference: str
    input_values: dict[str, str]
    amount: Decimal


@dataclass(frozen=True)
class BillInquiry:
    input_values: dict[str, str]
    amount_due: Decimal = Decimal("0.00")
