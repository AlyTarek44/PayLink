"""Parser for biller settlement CSV files (docs/contracts/billers.md section 8)."""

import csv
import io
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.core.errors import ValidationError

REQUIRED_COLUMNS = ("payment_reference", "amount")


@dataclass(frozen=True, slots=True)
class SettlementRow:
    payment_reference: str
    amount: Decimal
    biller_reference: str | None = None
    settled_at: str | None = None


def parse_settlement_csv(text: str) -> list[SettlementRow]:
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    if any(column not in header for column in REQUIRED_COLUMNS):
        raise ValidationError(f"Settlement file must have columns {', '.join(REQUIRED_COLUMNS)}")
    rows: list[SettlementRow] = []
    seen: set[str] = set()
    for number, raw in enumerate(reader, start=2):
        reference = (raw["payment_reference"] or "").strip()
        if not reference:
            raise ValidationError(f"Line {number}: payment_reference is empty")
        if reference in seen:
            raise ValidationError(f"Line {number}: duplicate payment_reference {reference}")
        try:
            amount = Decimal((raw["amount"] or "").strip()).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError) as error:
            raise ValidationError(f"Line {number}: amount is not a number") from error
        if amount < 0:
            raise ValidationError(f"Line {number}: amount must not be negative")
        seen.add(reference)
        rows.append(
            SettlementRow(
                reference,
                amount,
                (raw.get("biller_reference") or None),
                (raw.get("settled_at") or None),
            )
        )
    return rows
