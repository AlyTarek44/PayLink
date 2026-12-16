"""FeeService implementing Person B's FeePort (initial monolithic version before Strategy)."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import FeeRuleNotFoundError, ValidationError
from app.core.money import ensure_non_negative, ensure_positive, quantize_egp, to_decimal
from app.modules.fees.models import CommissionRule, FeeRule, FeeTier, Promotion


@dataclass(frozen=True, slots=True)
class ServiceDescriptor:
    """Minimal catalog metadata FeeService needs to select a rule and promotion."""

    service_id: int
    biller_id: int
    category: str


class ServiceLookupPort(Protocol):
    """Port to resolve service_id -> (biller_id, category) from Biller Catalog."""

    def get_descriptor(self, service_id: int) -> ServiceDescriptor:
        """Return the biller_id and category for a biller_service ID."""
        ...


class FeeService:
    """Calculates service fees and agent commissions (initial if/elif implementation)."""

    def __init__(
        self,
        session: Session,
        service_lookup: ServiceLookupPort | None = None,
    ) -> None:
        self._session = session
        self._service_lookup = service_lookup

    def calculate_fee(self, service_id: int, amount: Decimal, at: datetime) -> Decimal:
        """Calculate the fee for a service and amount at a given timestamp (FeePort)."""
        valid_amount = ensure_positive(amount, field="amount")
        if self._service_lookup is None:
            raise ValidationError("FeeService requires a service_lookup to resolve service_id")
        descriptor = self._service_lookup.get_descriptor(service_id)
        return self.calculate_fee_for_category(
            category=descriptor.category,
            biller_id=descriptor.biller_id,
            amount=valid_amount,
            at=at,
        )

    def calculate_fee_for_category(
        self,
        *,
        category: str,
        biller_id: int | None,
        amount: Decimal,
        at: datetime,
    ) -> Decimal:
        """Calculate the fee using inline rule-type branching (to be refactored to Strategy)."""
        valid_amount = ensure_positive(amount, field="amount")
        if biller_id is not None and self._has_active_promotion(biller_id, at.date()):
            return Decimal("0.00")

        rule = self._session.scalar(select(FeeRule).where(FeeRule.category == category.upper()))
        if rule is None:
            raise FeeRuleNotFoundError(f"No fee rule configured for category {category!r}")

        rule_type = rule.rule_type.upper()
        if rule_type == "FIXED":
            if rule.fixed_fee is None:
                raise ValidationError(f"FIXED rule for {rule.category} missing fixed_fee")
            return ensure_non_negative(rule.fixed_fee, field="fixed_fee")

        elif rule_type == "PERCENTAGE":
            if rule.rate is None or rule.minimum_fee is None:
                raise ValidationError(
                    f"PERCENTAGE rule for {rule.category} missing rate/minimum_fee"
                )
            rate = to_decimal(rule.rate)
            if rate < Decimal("0"):
                raise ValidationError("rate cannot be negative")
            minimum_fee = ensure_non_negative(rule.minimum_fee, field="minimum_fee")
            raw_fee = quantize_egp(valid_amount * rate)
            return max(raw_fee, minimum_fee)

        elif rule_type == "TIERED":
            if not rule.tiers:
                raise ValidationError(f"TIERED rule for {rule.category} has no tiers")
            bounded = sorted(
                (t for t in rule.tiers if t.up_to_amount is not None),
                key=lambda t: to_decimal(t.up_to_amount),  # type: ignore[arg-type]
            )
            unbounded = [t for t in rule.tiers if t.up_to_amount is None]
            for tier in (*bounded, *unbounded):
                if tier.up_to_amount is None or valid_amount <= quantize_egp(tier.up_to_amount):
                    return ensure_non_negative(tier.fee, field="tier.fee")
            raise ValidationError(f"No fee tier covers amount {valid_amount}")

        else:
            raise ValidationError(f"Unsupported fee rule_type: {rule.rule_type!r}")

    def calculate_commission(self, fee: Decimal) -> Decimal:
        """Calculate agent commission from a service fee (FeePort)."""
        valid_fee = ensure_non_negative(fee, field="fee")
        rule = self._session.scalar(select(CommissionRule).order_by(CommissionRule.id.desc()))
        rate = to_decimal(rule.rate) if rule is not None else Decimal("0.4000")
        return quantize_egp(valid_fee * rate)

    def list_fee_rules(self) -> list[FeeRule]:
        """Return all configured fee rules ordered by category."""
        return list(self._session.scalars(select(FeeRule).order_by(FeeRule.category)))

    def upsert_fee_rule(
        self,
        *,
        category: str,
        rule_type: str,
        fixed_fee: Decimal | None = None,
        rate: Decimal | None = None,
        minimum_fee: Decimal | None = None,
        tiers: list[tuple[Decimal | None, Decimal]] | None = None,
    ) -> FeeRule:
        """Create or update a fee rule in DB configuration (FR-24)."""
        cat = category.upper()
        rtype = rule_type.upper()
        rule = self._session.scalar(select(FeeRule).where(FeeRule.category == cat))
        if rule is None:
            rule = FeeRule(category=cat, rule_type=rtype)
            self._session.add(rule)

        rule.rule_type = rtype
        rule.fixed_fee = (
            ensure_non_negative(fixed_fee, "fixed_fee") if fixed_fee is not None else None
        )
        rule.rate = to_decimal(rate) if rate is not None else None
        rule.minimum_fee = (
            ensure_non_negative(minimum_fee, "minimum_fee") if minimum_fee is not None else None
        )
        rule.tiers.clear()
        self._session.flush()

        if tiers:
            for up_to, tier_fee in tiers:
                rule.tiers.append(
                    FeeTier(
                        up_to_amount=quantize_egp(up_to) if up_to is not None else None,
                        fee=ensure_non_negative(tier_fee, "tier.fee"),
                    )
                )
        self._session.flush()
        return rule

    def create_promotion(self, *, biller_id: int, start_date: date, end_date: date) -> Promotion:
        """Create a zero-fee promotion period for a biller."""
        if end_date < start_date:
            raise ValidationError("Promotion end_date cannot be before start_date")
        promo = Promotion(biller_id=biller_id, start_date=start_date, end_date=end_date)
        self._session.add(promo)
        self._session.flush()
        return promo

    def _has_active_promotion(self, biller_id: int, on_date: date) -> bool:
        promos = self._session.scalars(
            select(Promotion).where(
                Promotion.biller_id == biller_id,
                Promotion.start_date <= on_date,
                Promotion.end_date >= on_date,
            )
        )
        return promos.first() is not None
