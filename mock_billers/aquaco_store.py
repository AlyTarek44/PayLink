from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class AquaCoPayment:
    external_ref: str
    account_ref: str
    paid_amount: Decimal
    currency_code: str
    result_code: str
    receipt_no: str | None = None
    status_text: str | None = None
    failure_detail: str | None = None


PAYMENTS: dict[str, AquaCoPayment] = {}
_INITIAL_RECEIPT_SEQ = 991043
_receipt_seq = _INITIAL_RECEIPT_SEQ


def next_receipt_no() -> str:
    global _receipt_seq
    _receipt_seq += 1
    return f"AQ-{_receipt_seq}"


def get_payment(external_ref: str) -> AquaCoPayment | None:
    return PAYMENTS.get(external_ref)


def save_payment(payment: AquaCoPayment) -> AquaCoPayment:
    PAYMENTS[payment.external_ref] = payment
    return payment


def reset_store() -> None:
    global _receipt_seq
    PAYMENTS.clear()
    _receipt_seq = _INITIAL_RECEIPT_SEQ
