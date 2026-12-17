import csv
import io
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from mock_billers import aquaco_store, store, topupnet_store

_CSV_HEADER = ("payment_reference", "amount", "biller_reference", "settled_at")
_DATE_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_BILLER_PREFIXES: dict[str, str] = {
    "ELECTROCO": "EC",
    "AQUACO": "AQ",
    "TOPUPNET": "TUN",
}
_DEFAULT_NOT_FOUND_REFERENCE = "PAY-2026-999999"
_DEFAULT_NOT_FOUND_AMOUNT = Decimal("99.00")


@dataclass(frozen=True)
class SettlementRow:
    payment_reference: str
    amount: Decimal
    biller_reference: str
    settled_at: str


@dataclass(frozen=True)
class SettlementFile:
    filename: str
    row_count: int
    csv: str


class SettlementError(Exception):
    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"{error_code}: {message}")


def _validate_biller_code(biller_code: str) -> str:
    if not isinstance(biller_code, str) or not biller_code.strip():
        raise SettlementError("UNSUPPORTED_BILLER", f"Unsupported biller code: {biller_code}")
    normalized = biller_code.strip().upper()
    if normalized not in _BILLER_PREFIXES:
        raise SettlementError("UNSUPPORTED_BILLER", f"Unsupported biller code: {biller_code}")
    return normalized


def _validate_business_date(business_date: str) -> str:
    if not isinstance(business_date, str) or not _DATE_PATTERN.fullmatch(business_date):
        raise SettlementError(
            "INVALID_BUSINESS_DATE",
            f"Invalid business_date {business_date!r}; expected YYYY-MM-DD",
        )
    try:
        date.fromisoformat(business_date)
    except ValueError as exc:
        raise SettlementError(
            "INVALID_BUSINESS_DATE",
            f"Invalid calendar date: {business_date}",
        ) from exc
    return business_date


def _parse_positive_amount(raw_value: object, field_name: str) -> Decimal:
    if isinstance(raw_value, bool) or not isinstance(raw_value, (str, int, Decimal)):
        raise SettlementError(
            "INVALID_AMOUNT",
            f"Field {field_name!r} must be a positive decimal amount",
        )
    try:
        amount = raw_value if isinstance(raw_value, Decimal) else Decimal(str(raw_value))
    except InvalidOperation as exc:
        raise SettlementError(
            "INVALID_AMOUNT",
            f"Field {field_name!r} is not a valid decimal number",
        ) from exc
    if not amount.is_finite() or amount <= Decimal("0"):
        raise SettlementError(
            "INVALID_AMOUNT",
            f"Field {field_name!r} must be finite and greater than 0",
        )
    try:
        rounded = amount.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise SettlementError(
            "INVALID_AMOUNT",
            f"Field {field_name!r} exceeds supported decimal precision",
        ) from exc
    if rounded <= Decimal("0"):
        raise SettlementError(
            "INVALID_AMOUNT",
            f"Field {field_name!r} must remain greater than 0 after rounding to 2 decimals",
        )
    return rounded


def _require_non_empty_str(anomaly: dict[str, Any], field_name: str) -> str:
    raw_value = anomaly.get(field_name)
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise SettlementError(
            "INVALID_ANOMALY",
            f"Anomaly requires a non-empty string field {field_name!r}",
        )
    return raw_value.strip()


def _format_settled_at(raw_value: datetime | str | None, fallback: str) -> str:
    if raw_value is None:
        return fallback
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return fallback
        try:
            dt = datetime.fromisoformat(stripped)
        except ValueError:
            return fallback
    else:
        dt = raw_value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _collect_confirmed_rows(biller_code: str, business_date: str) -> list[SettlementRow]:
    fallback_time = f"{business_date}T12:00:00Z"
    rows: list[SettlementRow] = []

    if biller_code == "ELECTROCO":
        for payment in store.PAYMENTS.values():
            if payment.status == "confirmed":
                rows.append(
                    SettlementRow(
                        payment_reference=payment.reference,
                        amount=_parse_positive_amount(payment.amount, "amount"),
                        biller_reference=payment.biller_txn_id or "",
                        settled_at=_format_settled_at(payment.confirmed_at, fallback_time),
                    )
                )
    elif biller_code == "AQUACO":
        for payment in aquaco_store.PAYMENTS.values():
            if payment.result_code == "00":
                rows.append(
                    SettlementRow(
                        payment_reference=payment.external_ref,
                        amount=_parse_positive_amount(payment.paid_amount, "paid_amount"),
                        biller_reference=payment.receipt_no or "",
                        settled_at=fallback_time,
                    )
                )
    else:
        for record in topupnet_store.all_topups():
            if record.status == "success":
                rows.append(
                    SettlementRow(
                        payment_reference=record.payment_reference,
                        amount=_parse_positive_amount(record.amount_egp, "amount_egp"),
                        biller_reference=record.biller_txn_id or "",
                        settled_at=_format_settled_at(record.processed_at, fallback_time),
                    )
                )

    rows.sort(key=lambda row: row.payment_reference)
    return rows


def _find_row_index(rows: list[SettlementRow], payment_reference: str) -> int | None:
    for index, row in enumerate(rows):
        if row.payment_reference == payment_reference:
            return index
    return None


def _apply_anomaly(
    rows: list[SettlementRow],
    anomaly: Any,
    prefix: str,
    business_date: str,
) -> None:
    if not isinstance(anomaly, dict):
        raise SettlementError("INVALID_ANOMALY", "Each anomaly must be a JSON object")

    raw_type = anomaly.get("type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise SettlementError(
            "INVALID_ANOMALY",
            "Anomaly requires a non-empty string field 'type'",
        )
    anomaly_type = raw_type.strip().upper()

    if anomaly_type == "AMOUNT_MISMATCH":
        payment_reference = _require_non_empty_str(anomaly, "payment_reference")
        if "override_amount" not in anomaly or anomaly["override_amount"] is None:
            raise SettlementError(
                "INVALID_ANOMALY",
                "AMOUNT_MISMATCH requires 'override_amount'",
            )
        override_amount = _parse_positive_amount(anomaly["override_amount"], "override_amount")
        index = _find_row_index(rows, payment_reference)
        if index is None:
            raise SettlementError(
                "ANOMALY_TARGET_NOT_FOUND",
                f"Payment reference {payment_reference} not found in settlement rows",
            )
        rows[index] = replace(rows[index], amount=override_amount)
        return

    if anomaly_type == "COMPLETED_BUT_MISSING":
        payment_reference = _require_non_empty_str(anomaly, "payment_reference")
        index = _find_row_index(rows, payment_reference)
        if index is None:
            raise SettlementError(
                "ANOMALY_TARGET_NOT_FOUND",
                f"Payment reference {payment_reference} not found in settlement rows",
            )
        rows.pop(index)
        return

    if anomaly_type == "FAILED_BUT_IN_FILE":
        payment_reference = _require_non_empty_str(anomaly, "payment_reference")
        if _find_row_index(rows, payment_reference) is not None:
            return
        if "amount" not in anomaly or anomaly["amount"] is None:
            raise SettlementError(
                "INVALID_ANOMALY",
                "FAILED_BUT_IN_FILE requires 'amount' when the row is not already present",
            )
        amount = _parse_positive_amount(anomaly["amount"], "amount")
        rows.append(
            SettlementRow(
                payment_reference=payment_reference,
                amount=amount,
                biller_reference=f"{prefix}-FAILED-IN-FILE",
                settled_at=f"{business_date}T12:00:00Z",
            )
        )
        return

    if anomaly_type == "NOT_FOUND_IN_PAYLINK":
        if "payment_reference" not in anomaly or anomaly["payment_reference"] is None:
            payment_reference = _DEFAULT_NOT_FOUND_REFERENCE
        else:
            payment_reference = _require_non_empty_str(anomaly, "payment_reference")
        if _find_row_index(rows, payment_reference) is not None:
            raise SettlementError(
                "ANOMALY_REFERENCE_EXISTS",
                f"Payment reference {payment_reference} already exists in settlement rows",
            )
        if "amount" not in anomaly or anomaly["amount"] is None:
            amount = _DEFAULT_NOT_FOUND_AMOUNT
        else:
            amount = _parse_positive_amount(anomaly["amount"], "amount")
        rows.append(
            SettlementRow(
                payment_reference=payment_reference,
                amount=amount,
                biller_reference=f"{prefix}-UNKNOWN",
                settled_at=f"{business_date}T23:59:00Z",
            )
        )
        return

    raise SettlementError(
        "UNKNOWN_ANOMALY_TYPE",
        f"Unknown anomaly type: {raw_type}",
    )


def _render_csv(rows: list[SettlementRow]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=",", lineterminator="\n")
    writer.writerow(_CSV_HEADER)
    for row in rows:
        writer.writerow(
            [
                row.payment_reference,
                f"{row.amount:.2f}",
                row.biller_reference,
                row.settled_at,
            ]
        )
    return buffer.getvalue()


def generate_settlement(
    biller_code: str,
    business_date: str,
    anomalies: list[Any] | None = None,
) -> SettlementFile:
    normalized_biller = _validate_biller_code(biller_code)
    normalized_date = _validate_business_date(business_date)

    anomaly_list = [] if anomalies is None else anomalies
    if not isinstance(anomaly_list, list):
        raise SettlementError("INVALID_ANOMALY", "Anomalies must be a list")

    prefix = _BILLER_PREFIXES[normalized_biller]
    rows = _collect_confirmed_rows(normalized_biller, normalized_date)
    for anomaly in anomaly_list:
        _apply_anomaly(rows, anomaly, prefix, normalized_date)

    rows.sort(key=lambda row: row.payment_reference)
    filename = f"settlement_{normalized_biller.lower()}_{normalized_date}.csv"
    return SettlementFile(
        filename=filename,
        row_count=len(rows),
        csv=_render_csv(rows),
    )
