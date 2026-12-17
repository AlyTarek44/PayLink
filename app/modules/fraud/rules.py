from abc import ABC, abstractmethod

from app.modules.payments.types import FraudContext, RejectionReason


class FraudRule(ABC):
    @abstractmethod
    def check(self, ctx: FraudContext) -> RejectionReason | None:
        """Return a RejectionReason if the rule fails, or None if it passes."""


class BlockedAccountRule(FraudRule):
    def check(self, ctx: FraudContext) -> RejectionReason | None:
        if ctx.is_blocked:
            return RejectionReason.ACCOUNT_BLOCKED
        return None


class AmountRangeRule(FraudRule):
    def check(self, ctx: FraudContext) -> RejectionReason | None:
        if ctx.amount < ctx.min_payment:
            return RejectionReason.BELOW_MINIMUM
        if ctx.amount > ctx.max_payment:
            return RejectionReason.ABOVE_MAXIMUM
        return None


class DailyLimitRule(FraudRule):
    def check(self, ctx: FraudContext) -> RejectionReason | None:
        if ctx.spent_today + ctx.total > ctx.daily_limit:
            return RejectionReason.DAILY_LIMIT_EXCEEDED
        return None


class VelocityRule(FraudRule):
    def check(self, ctx: FraudContext) -> RejectionReason | None:
        if ctx.recent_attempts >= ctx.max_payments:
            return RejectionReason.VELOCITY_EXCEEDED
        return None
