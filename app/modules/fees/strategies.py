"""Strategy pattern implementations for PayLink fee calculation."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.core.errors import ValidationError
from app.core.money import ensure_non_negative, ensure_positive, quantize_egp, to_decimal
from app.modules.fees.models import FeeRule


class FeeStrategy(ABC):
    """Strategy interface for computing a service fee from a bill amount."""

    @abstractmethod
    def calculate(self, amount: Decimal) -> Decimal:
        """Compute the exact EGP fee for the given payment amount."""


class FixedFeeStrategy(FeeStrategy):
    """Fixed flat fee (e.g. 2.50 EGP for electricity and water)."""

    def __init__(self, fixed_fee: Decimal) -> None:
        self._fixed_fee = ensure_non_negative(fixed_fee, field="fixed_fee")

    def calculate(self, amount: Decimal) -> Decimal:
        ensure_positive(amount, field="amount")
        return self._fixed_fee


class PercentageFeeStrategy(FeeStrategy):
    """Percentage fee with a floor minimum (e.g. 1.5%, minimum 1.00 EGP)."""

    def __init__(self, rate: Decimal, minimum_fee: Decimal) -> None:
        self._rate = to_decimal(rate)
        if self._rate < Decimal("0"):
            raise ValidationError("rate cannot be negative")
        self._minimum_fee = ensure_non_negative(minimum_fee, field="minimum_fee")

    def calculate(self, amount: Decimal) -> Decimal:
        valid_amount = ensure_positive(amount, field="amount")
        raw = quantize_egp(valid_amount * self._rate)
        return max(raw, self._minimum_fee)


@dataclass(frozen=True, slots=True)
class TierSpec:
    """Single upper-bounded (or open-ended) fee tier."""

    up_to_amount: Decimal | None
    fee: Decimal


class TieredFeeStrategy(FeeStrategy):
    """Tiered fee schedule (e.g. internet: 2.00 EGP <= 200, 4.00 EGP > 200)."""

    def __init__(self, tiers: Sequence[TierSpec]) -> None:
        if not tiers:
            raise ValidationError("TieredFeeStrategy requires at least one tier")
        bounded = sorted(
            (t for t in tiers if t.up_to_amount is not None),
            key=lambda t: to_decimal(t.up_to_amount),  # type: ignore[arg-type]
        )
        unbounded = [t for t in tiers if t.up_to_amount is None]
        self._tiers = [
            TierSpec(
                up_to_amount=quantize_egp(t.up_to_amount) if t.up_to_amount is not None else None,
                fee=ensure_non_negative(t.fee, field="tier.fee"),
            )
            for t in (*bounded, *unbounded)
        ]

    def calculate(self, amount: Decimal) -> Decimal:
        valid_amount = ensure_positive(amount, field="amount")
        for tier in self._tiers:
            if tier.up_to_amount is None or valid_amount <= tier.up_to_amount:
                return tier.fee
        raise ValidationError(f"No fee tier covers amount {valid_amount}")


def build_strategy_from_rule(rule: FeeRule) -> FeeStrategy:
    """Construct the concrete FeeStrategy corresponding to a persisted FeeRule."""
    rule_type = rule.rule_type.upper()
    if rule_type == "FIXED":
        if rule.fixed_fee is None:
            raise ValidationError(f"FIXED rule for {rule.category} missing fixed_fee")
        return FixedFeeStrategy(to_decimal(rule.fixed_fee))
    if rule_type == "PERCENTAGE":
        if rule.rate is None or rule.minimum_fee is None:
            raise ValidationError(f"PERCENTAGE rule for {rule.category} missing rate/minimum_fee")
        return PercentageFeeStrategy(
            rate=to_decimal(rule.rate),
            minimum_fee=to_decimal(rule.minimum_fee),
        )
    if rule_type == "TIERED":
        specs = [
            TierSpec(
                up_to_amount=to_decimal(t.up_to_amount) if t.up_to_amount is not None else None,
                fee=to_decimal(t.fee),
            )
            for t in rule.tiers
        ]
        return TieredFeeStrategy(specs)
    raise ValidationError(f"Unsupported fee rule_type: {rule.rule_type!r}")
