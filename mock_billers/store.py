from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal


@dataclass
class ElectroCoPayment:
    reference: str
    meter: str
    amount: Decimal
    status: str
    biller_txn_id: str | None = None
    error_code: str | None = None
    ready_at: datetime | None = None
    confirmed_at: datetime | None = None


PAYMENTS: dict[str, ElectroCoPayment] = {}
_TXN_COUNTER = 0


def next_biller_txn_id(now: datetime | None = None) -> str:
    global _TXN_COUNTER
    _TXN_COUNTER += 1
    ts = (now or datetime.now(UTC)).astimezone(UTC)
    return f"EC-{ts.strftime('%Y%m%d')}-{_TXN_COUNTER:05d}"


def get_payment(reference: str) -> ElectroCoPayment | None:
    return PAYMENTS.get(reference)


def save_payment(payment: ElectroCoPayment) -> ElectroCoPayment:
    PAYMENTS[payment.reference] = payment
    return payment


def reset_store() -> None:
    global _TXN_COUNTER
    PAYMENTS.clear()
    _TXN_COUNTER = 0
