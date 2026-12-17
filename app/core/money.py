"""Exact decimal money helpers for EGP amounts."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

EGP_QUANT = Decimal("0.01")


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert a non-float numeric value into an exact Decimal."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Money amounts must use Decimal, int, or str — never float")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Money amount must be finite")
        return value
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid money amount: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError("Money amount must be finite")
    return dec


def quantize_egp(value: Decimal | int | str) -> Decimal:
    """Round an EGP amount to two decimal places using ROUND_HALF_UP."""
    return to_decimal(value).quantize(EGP_QUANT, rounding=ROUND_HALF_UP)


def format_egp(value: Decimal | int | str) -> str:
    """Format an EGP amount as a fixed two-decimal string."""
    return f"{quantize_egp(value):.2f}"


def ensure_positive(value: Decimal | int | str, field: str = "amount") -> Decimal:
    """Validate that a monetary amount is strictly greater than zero."""
    amount = quantize_egp(value)
    if amount <= Decimal("0.00"):
        raise ValueError(f"{field} must be greater than 0.00")
    return amount


def ensure_non_negative(value: Decimal | int | str, field: str = "amount") -> Decimal:
    """Validate that a monetary amount is zero or greater."""
    amount = quantize_egp(value)
    if amount < Decimal("0.00"):
        raise ValueError(f"{field} cannot be negative")
    return amount
