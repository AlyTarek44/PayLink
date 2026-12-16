from decimal import Decimal

from app.modules.fraud.chain import FraudChain, default_fraud_chain
from app.modules.fraud.rules import (
    AmountRangeRule,
    BlockedAccountRule,
    DailyLimitRule,
    VelocityRule,
)
from app.modules.payments.types import FraudContext, RejectionReason


def make_context(**overrides: object) -> FraudContext:
    defaults: dict[str, object] = {
        "customer_id": 1,
        "amount": Decimal("100.00"),
        "total": Decimal("105.00"),
        "is_blocked": False,
        "min_payment": Decimal("10.00"),
        "max_payment": Decimal("1000.00"),
        "daily_limit": Decimal("2000.00"),
        "spent_today": Decimal("200.00"),
        "recent_attempts": 1,
        "max_payments": 5,
    }
    defaults.update(overrides)
    return FraudContext(**defaults)  # type: ignore[arg-type]


def test_blocked_account_rule() -> None:
    rule = BlockedAccountRule()
    assert rule.check(make_context(is_blocked=False)) is None
    assert rule.check(make_context(is_blocked=True)) == RejectionReason.ACCOUNT_BLOCKED


def test_amount_range_rule() -> None:
    rule = AmountRangeRule()
    assert rule.check(make_context(amount=Decimal("100.00"))) is None
    assert rule.check(make_context(amount=Decimal("10.00"))) is None
    assert rule.check(make_context(amount=Decimal("1000.00"))) is None
    assert rule.check(make_context(amount=Decimal("9.99"))) == RejectionReason.BELOW_MINIMUM
    assert rule.check(make_context(amount=Decimal("1000.01"))) == RejectionReason.ABOVE_MAXIMUM


def test_daily_limit_rule() -> None:
    rule = DailyLimitRule()
    assert (
        rule.check(
            make_context(
                spent_today=Decimal("1800.00"),
                total=Decimal("200.00"),
                daily_limit=Decimal("2000.00"),
            )
        )
        is None
    )
    assert (
        rule.check(
            make_context(
                spent_today=Decimal("1800.00"),
                total=Decimal("200.01"),
                daily_limit=Decimal("2000.00"),
            )
        )
        == RejectionReason.DAILY_LIMIT_EXCEEDED
    )


def test_velocity_rule() -> None:
    rule = VelocityRule()
    assert rule.check(make_context(recent_attempts=4, max_payments=5)) is None
    assert rule.check(make_context(recent_attempts=5, max_payments=5)) == (
        RejectionReason.VELOCITY_EXCEEDED
    )


def test_chain_passes_when_all_rules_ok() -> None:
    chain = default_fraud_chain()
    assert chain.evaluate(make_context()) is None


def test_chain_stops_at_first_rejection_in_order() -> None:
    chain = default_fraud_chain()

    # Blocked beats amount, daily limit, and velocity
    blocked_ctx = make_context(
        is_blocked=True,
        amount=Decimal("1.00"),
        spent_today=Decimal("5000.00"),
        recent_attempts=10,
    )
    assert chain.evaluate(blocked_ctx) == RejectionReason.ACCOUNT_BLOCKED

    # Amount beats daily limit and velocity when not blocked
    amount_ctx = make_context(
        is_blocked=False,
        amount=Decimal("5000.00"),
        spent_today=Decimal("5000.00"),
        recent_attempts=10,
    )
    assert chain.evaluate(amount_ctx) == RejectionReason.ABOVE_MAXIMUM

    # Daily limit beats velocity when blocked and amount pass
    daily_ctx = make_context(
        is_blocked=False,
        amount=Decimal("100.00"),
        total=Decimal("1900.00"),
        spent_today=Decimal("200.00"),
        daily_limit=Decimal("2000.00"),
        recent_attempts=10,
    )
    assert chain.evaluate(daily_ctx) == RejectionReason.DAILY_LIMIT_EXCEEDED

    # Velocity triggers when earlier rules pass
    velocity_ctx = make_context(
        is_blocked=False,
        amount=Decimal("100.00"),
        total=Decimal("105.00"),
        spent_today=Decimal("200.00"),
        daily_limit=Decimal("2000.00"),
        recent_attempts=5,
        max_payments=5,
    )
    assert chain.evaluate(velocity_ctx) == RejectionReason.VELOCITY_EXCEEDED


def test_custom_fraud_chain_order() -> None:
    chain = FraudChain([VelocityRule(), BlockedAccountRule()])
    ctx = make_context(is_blocked=True, recent_attempts=5, max_payments=5)
    assert chain.evaluate(ctx) == RejectionReason.VELOCITY_EXCEEDED
