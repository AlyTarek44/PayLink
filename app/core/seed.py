"""Idempotent money-configuration seeder (Section 2.6 business rules)."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_FEE_RULES,
    DEFAULT_LIMIT_POLICIES,
    DEFAULT_VELOCITY_POLICY,
    load_app_settings,
)
from app.modules.accounts.models import (
    Account,
    AccountStatus,
    AccountType,
    LimitPolicy,
    StaffRole,
    StaffUser,
    VelocityPolicy,
    Wallet,
)
from app.modules.fees.models import CommissionRule, FeeRule, FeeTier


def seed_money_config(session: Session) -> None:
    """Seed limits, velocity rule, fee rules, 40% commission, PayLink account, and staff.

    Safe to call multiple times (idempotent). Does not commit unless the caller commits.
    """
    settings = load_app_settings()

    paylink_account = session.scalar(
        select(Account).where(Account.account_type == AccountType.PAYLINK.value)
    )
    if paylink_account is None:
        paylink_account = Account(
            account_type=AccountType.PAYLINK.value,
            name=settings.paylink_account_name,
            status=AccountStatus.ACTIVE.value,
        )
        session.add(paylink_account)
        session.flush()
        session.add(Wallet(account_id=paylink_account.id))

    if session.scalar(select(StaffUser).where(StaffUser.role == StaffRole.ADMIN.value)) is None:
        session.add(StaffUser(name="System Admin", role=StaffRole.ADMIN.value))
    if session.scalar(select(StaffUser).where(StaffUser.role == StaffRole.SUPPORT.value)) is None:
        session.add(StaffUser(name="Support Agent", role=StaffRole.SUPPORT.value))

    for spec in DEFAULT_LIMIT_POLICIES:
        level = str(spec["verification_level"])
        existing_limit = session.scalar(
            select(LimitPolicy).where(LimitPolicy.verification_level == level)
        )
        if existing_limit is None:
            session.add(
                LimitPolicy(
                    verification_level=level,
                    daily_limit=Decimal(str(spec["daily_limit"])),
                    min_payment=Decimal(str(spec["min_payment"])),
                    max_payment=Decimal(str(spec["max_payment"])),
                )
            )

    if session.scalar(select(VelocityPolicy)) is None:
        session.add(
            VelocityPolicy(
                max_payments=DEFAULT_VELOCITY_POLICY["max_payments"],
                window_seconds=DEFAULT_VELOCITY_POLICY["window_seconds"],
                block_minutes=DEFAULT_VELOCITY_POLICY["block_minutes"],
            )
        )

    for spec in DEFAULT_FEE_RULES:
        category = str(spec["category"])
        if session.scalar(select(FeeRule).where(FeeRule.category == category)) is not None:
            continue
        rule = FeeRule(
            category=category,
            rule_type=str(spec["rule_type"]),
            fixed_fee=(
                Decimal(str(spec["fixed_fee"])) if spec.get("fixed_fee") is not None else None
            ),
            rate=Decimal(str(spec["rate"])) if spec.get("rate") is not None else None,
            minimum_fee=(
                Decimal(str(spec["minimum_fee"])) if spec.get("minimum_fee") is not None else None
            ),
        )
        session.add(rule)
        session.flush()
        for tier in spec.get("tiers", ()):  # type: ignore[union-attr]
            up_to = tier["up_to_amount"]
            session.add(
                FeeTier(
                    fee_rule_id=rule.id,
                    up_to_amount=Decimal(str(up_to)) if up_to is not None else None,
                    fee=Decimal(str(tier["fee"])),
                )
            )

    if session.scalar(select(CommissionRule)) is None:
        session.add(CommissionRule(rate=DEFAULT_COMMISSION_RATE))

    session.flush()
