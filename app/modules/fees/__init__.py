"""Fees and Commissions module (Strategy pattern)."""

from app.modules.fees.models import Commission, CommissionRule, FeeRule, FeeTier, Promotion
from app.modules.fees.service import FeeService, ServiceDescriptor, ServiceLookupPort
from app.modules.fees.strategies import (
    FeeStrategy,
    FixedFeeStrategy,
    PercentageFeeStrategy,
    TieredFeeStrategy,
    TierSpec,
    build_strategy_from_rule,
)

__all__ = [
    "Commission",
    "CommissionRule",
    "FeeRule",
    "FeeService",
    "FeeStrategy",
    "FeeTier",
    "FixedFeeStrategy",
    "PercentageFeeStrategy",
    "Promotion",
    "ServiceDescriptor",
    "ServiceLookupPort",
    "TierSpec",
    "TieredFeeStrategy",
    "build_strategy_from_rule",
]
