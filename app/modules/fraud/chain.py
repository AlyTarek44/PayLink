from collections.abc import Sequence

from app.modules.fraud.rules import (
    AmountRangeRule,
    BlockedAccountRule,
    DailyLimitRule,
    FraudRule,
    VelocityRule,
)
from app.modules.payments.types import FraudContext, RejectionReason


class FraudChain:
    def __init__(self, rules: Sequence[FraudRule]) -> None:
        self._rules: list[FraudRule] = list(rules)

    def evaluate(self, ctx: FraudContext) -> RejectionReason | None:
        for rule in self._rules:
            reason = rule.check(ctx)
            if reason is not None:
                return reason
        return None


def default_fraud_chain() -> FraudChain:
    return FraudChain(
        [
            BlockedAccountRule(),
            AmountRangeRule(),
            DailyLimitRule(),
            VelocityRule(),
        ]
    )
