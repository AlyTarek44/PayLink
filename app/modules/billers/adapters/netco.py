import csv
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.errors import (
    InquiryNotSupportedError,
    StatusQueryNotSupportedError,
)
from app.modules.billers.types import (
    BillerRequest,
    BillerResponse,
    BillerResult,
    BillInquiry,
)

OUTGOING_HEADERS = ("payment_reference", "account_number", "amount")
RESULTS_HEADERS = (
    "payment_reference",
    "account_number",
    "amount",
    "status",
    "biller_reference",
    "failure_reason",
)
_ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TWO_DECIMAL_PLACES = Decimal("0.01")


def _default_today() -> date:
    return datetime.now(timezone.utc).date()


def _normalize_batch_date(batch_date: str | date) -> str:
    if isinstance(batch_date, datetime):
        raise ValueError("batch_date must be a date or YYYY-MM-DD string, not datetime")
    if isinstance(batch_date, date):
        return batch_date.isoformat()
    if not isinstance(batch_date, str):
        raise ValueError(f"batch_date must be a date or YYYY-MM-DD string, got {batch_date!r}")
    cleaned = batch_date.strip()
    if _ISO_DATE_PATTERN.fullmatch(cleaned) is None:
        raise ValueError(f"batch_date must be in YYYY-MM-DD format, got {batch_date!r}")
    try:
        return date.fromisoformat(cleaned).isoformat()
    except ValueError as exc:
        raise ValueError(f"batch_date must be in YYYY-MM-DD format, got {batch_date!r}") from exc


def _format_decimal_amount(amount: Decimal) -> str:
    if not isinstance(amount, Decimal) or not amount.is_finite():
        raise ValueError(f"Amount must be a finite Decimal, got {amount!r}")
    if amount <= Decimal("0"):
        raise ValueError(f"Amount must be greater than zero, got {amount}")
    try:
        quantized = amount.quantize(_TWO_DECIMAL_PLACES)
    except InvalidOperation as exc:
        raise ValueError(f"Amount must have at most 2 decimal places, got {amount!r}") from exc
    if quantized != amount:
        raise ValueError(f"Amount must have at most 2 decimal places, got {amount}")
    return f"{quantized:.2f}"


def _parse_decimal_amount(raw_amount: str, line_no: int) -> Decimal:
    cleaned = raw_amount.strip()
    if not cleaned:
        raise ValueError(f"Malformed CSV row at line {line_no}: missing amount")
    if "_" in cleaned or "e" in cleaned.lower():
        raise ValueError(f"Malformed CSV row at line {line_no}: invalid amount {raw_amount!r}")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(
            f"Malformed CSV row at line {line_no}: invalid Decimal amount {raw_amount!r}"
        ) from exc
    try:
        _format_decimal_amount(amount)
    except ValueError as exc:
        raise ValueError(f"Malformed CSV row at line {line_no}: {exc}") from exc
    return amount.quantize(_TWO_DECIMAL_PLACES)


def _extract_account_number(input_values: Mapping[str, str], payment_reference: str) -> str:
    raw_account = input_values.get("account_number")
    raw_customer = input_values.get("customer_number")
    account = raw_account.strip() if isinstance(raw_account, str) else ""
    customer = raw_customer.strip() if isinstance(raw_customer, str) else ""
    if account and customer and account != customer:
        raise ValueError(f"Conflicting account_number and customer_number for {payment_reference}")
    identifier = account or customer
    if not identifier:
        raise ValueError(
            f"Missing required account_number (or customer_number) for {payment_reference}"
        )
    return identifier


def _validate_outgoing_request(request: BillerRequest) -> tuple[str, str, str]:
    payment_reference = request.payment_reference.strip()
    if not payment_reference:
        raise ValueError("payment_reference must not be empty")
    account_number = _extract_account_number(request.input_values, payment_reference)
    formatted_amount = _format_decimal_amount(request.amount)
    return payment_reference, account_number, formatted_amount


def _read_outgoing_batch(csv_path: Path) -> dict[str, BillerRequest]:
    existing: dict[str, BillerRequest] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"Outgoing CSV is missing header row: {csv_path}")
        header = [col.strip() for col in reader.fieldnames]
        if header != list(OUTGOING_HEADERS):
            raise ValueError(f"Outgoing CSV has unexpected header {header!r}: {csv_path}")
        reader.fieldnames = header

        for line_no, row in enumerate(reader, start=2):
            if None in row or any(row[col] is None for col in OUTGOING_HEADERS):
                raise ValueError(f"Malformed outgoing CSV row at line {line_no}: {csv_path}")
            payment_reference = row["payment_reference"].strip()
            account_number = row["account_number"].strip()
            if not payment_reference or not account_number:
                raise ValueError(f"Malformed outgoing CSV row at line {line_no}: empty field")
            if payment_reference in existing:
                raise ValueError(
                    f"Duplicate payment_reference in outgoing CSV at line {line_no}: "
                    f"{payment_reference}"
                )
            amount = _parse_decimal_amount(row["amount"], line_no)
            existing[payment_reference] = BillerRequest(
                payment_reference=payment_reference,
                input_values={"account_number": account_number},
                amount=amount,
            )
    return existing


def write_outgoing_batch(
    requests: Iterable[BillerRequest],
    batch_date: str | date,
    output_dir: str | Path,
) -> Path:
    date_str = _normalize_batch_date(batch_date)
    rows: list[tuple[str, str, str]] = []
    seen_refs: set[str] = set()

    for request in requests:
        payment_reference, account_number, formatted_amount = _validate_outgoing_request(request)
        if payment_reference in seen_refs:
            raise ValueError(f"Duplicate payment_reference in outgoing batch: {payment_reference}")
        seen_refs.add(payment_reference)
        rows.append((payment_reference, account_number, formatted_amount))

    rows.sort(key=lambda row: row[0])

    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    output_path = target_dir / f"netco_outgoing_{date_str}.csv"

    # Use newline="" with lineterminator="\n" so Windows also writes clean LF line endings.
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(OUTGOING_HEADERS)
        writer.writerows(rows)

    return output_path


def parse_results_batch(csv_path: str | Path) -> list[tuple[str, BillerResponse]]:
    path = Path(csv_path)
    results: list[tuple[str, BillerResponse]] = []
    seen_refs: set[str] = set()

    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"Results CSV is missing header row: {path}")
        header = [col.strip() for col in reader.fieldnames]
        if len(set(header)) != len(header):
            raise ValueError(f"Results CSV has duplicate column names: {path}")
        missing = [col for col in RESULTS_HEADERS if col not in header]
        if missing:
            raise ValueError(f"Results CSV is missing required columns {missing}: {path}")
        reader.fieldnames = header

        for line_no, row in enumerate(reader, start=2):
            if None in row or any(row[col] is None for col in RESULTS_HEADERS):
                raise ValueError(f"Malformed results CSV row at line {line_no}: {path}")

            payment_reference = row["payment_reference"].strip()
            account_number = row["account_number"].strip()
            if not payment_reference:
                raise ValueError(f"Malformed results CSV row at line {line_no}: empty reference")
            if payment_reference in seen_refs:
                raise ValueError(
                    f"Duplicate payment_reference in results CSV at line {line_no}: "
                    f"{payment_reference}"
                )
            if not account_number:
                raise ValueError(
                    f"Malformed results CSV row at line {line_no}: empty account_number"
                )
            _parse_decimal_amount(row["amount"], line_no)

            status = row["status"].strip().upper()
            biller_txn_id = row["biller_reference"].strip() or None
            raw_reason = row["failure_reason"].strip() or None

            if status == "SUCCESS":
                response = BillerResponse(
                    result=BillerResult.CONFIRMED,
                    biller_txn_id=biller_txn_id,
                    error_code=None,
                    failure_reason=None,
                )
            elif status == "FAILED":
                failure_reason = (
                    f"NetCo refused payment: {raw_reason}"
                    if raw_reason
                    else "NetCo refused payment"
                )
                response = BillerResponse(
                    result=BillerResult.REFUSED,
                    biller_txn_id=biller_txn_id,
                    error_code=raw_reason,
                    failure_reason=failure_reason,
                )
            else:
                # Never map pending, unknown, or missing statuses to REFUSED.
                response = BillerResponse(
                    result=BillerResult.NO_ANSWER,
                    biller_txn_id=biller_txn_id,
                    error_code=status or "MISSING_STATUS",
                    failure_reason=raw_reason,
                )

            seen_refs.add(payment_reference)
            results.append((payment_reference, response))

    return results


class NetCoAdapter(BillerAdapter):
    def __init__(
        self,
        batch_dir: str | Path = "data/netco",
        batch_date: str | date | None = None,
        clock: Callable[[], date] | None = None,
    ) -> None:
        self.batch_dir = Path(batch_dir)
        self._batch_date = _normalize_batch_date(batch_date) if batch_date is not None else None
        self._clock = clock if clock is not None else _default_today

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        raise InquiryNotSupportedError("NetCo does not support live bill inquiries.")

    def pay(self, request: BillerRequest) -> BillerResponse:
        payment_reference, account_number, formatted_amount = _validate_outgoing_request(request)
        date_str = self._batch_date if self._batch_date is not None else self._clock().isoformat()
        output_path = self.batch_dir / f"netco_outgoing_{date_str}.csv"

        queued = _read_outgoing_batch(output_path) if output_path.exists() else {}
        existing = queued.get(payment_reference)
        if existing is not None:
            existing_account = existing.input_values["account_number"]
            existing_amount = _format_decimal_amount(existing.amount)
            if existing_account == account_number and existing_amount == formatted_amount:
                return BillerResponse(result=BillerResult.ACCEPTED)
            raise ValueError(
                f"Duplicate payment_reference with conflicting data: {payment_reference}"
            )

        queued[payment_reference] = BillerRequest(
            payment_reference=payment_reference,
            input_values={"account_number": account_number},
            amount=Decimal(formatted_amount),
        )
        write_outgoing_batch(queued.values(), date_str, self.batch_dir)
        return BillerResponse(result=BillerResult.ACCEPTED)

    def query_status(self, reference: str) -> BillerResponse:
        raise StatusQueryNotSupportedError(
            "NetCo does not support live payment status queries; use the daily results CSV."
        )
