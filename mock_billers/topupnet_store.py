from dataclasses import dataclass
from decimal import Decimal

_STARTING_TXN_NUMBER = 7749200


@dataclass
class TopUpRecord:
    payment_reference: str
    phone_number: str
    amount_egp: Decimal
    currency: str
    biller_txn_id: str
    status: str = "pending"
    reason: str | None = None
    processed_at: str | None = None


_txn_counter = _STARTING_TXN_NUMBER
_records: dict[str, TopUpRecord] = {}


def reset_store() -> None:
    global _txn_counter
    _txn_counter = _STARTING_TXN_NUMBER
    _records.clear()


def next_biller_txn_id() -> str:
    global _txn_counter
    _txn_counter += 1
    return f"TUN-{_txn_counter:07d}"


def get_topup(payment_reference: str) -> TopUpRecord | None:
    return _records.get(payment_reference)


def all_topups() -> list[TopUpRecord]:
    return list(_records.values())


def create_topup(
    payment_reference: str,
    phone_number: str,
    amount_egp: Decimal,
    currency: str = "EGP",
) -> TopUpRecord:
    existing = _records.get(payment_reference)
    if existing is not None:
        return existing
    record = TopUpRecord(
        payment_reference=payment_reference,
        phone_number=phone_number,
        amount_egp=amount_egp.quantize(Decimal("0.01")),
        currency=currency,
        biller_txn_id=next_biller_txn_id(),
        status="pending",
    )
    _records[payment_reference] = record
    return record


def finalize_topup(
    payment_reference: str,
    status: str,
    reason: str | None,
    processed_at: str,
) -> TopUpRecord | None:
    record = _records.get(payment_reference)
    if record is None:
        return None
    record.status = status
    record.reason = reason
    record.processed_at = processed_at
    return record
