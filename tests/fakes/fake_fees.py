"""In-memory fee fake for payment tests."""

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal


class FakeFees:
    """In-memory fee calculator for tests."""

    def __init__(self) -> None:
        """Initialize the default fixed fee."""
        self._fixed_fee = Decimal("2.50")
        self._percentage_rate: Decimal | None = None
        self._should_fail = False

    def set_fixed_fee(self, amount: Decimal) -> None:
        """Set the fee to a fixed amount."""
        self._fixed_fee = amount
        self._percentage_rate = None

    def set_percentage_fee(self, rate: Decimal) -> None:
        """Set the fee to a percentage of the amount."""
        self._percentage_rate = rate

    def fail_next(self) -> None:
        """Make the next fee calculation fail."""
        self._should_fail = True

    def calculate_fee(
        self,
        service_id: int,
        amount: Decimal,
        at: datetime,
    ) -> Decimal:
        """Calculate the configured fee."""
        if self._should_fail:
            self._should_fail = False
            raise RuntimeError("Fee calculation failed")
        if self._percentage_rate is not None:
            return (amount * self._percentage_rate).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        return self._fixed_fee

    def calculate_commission(self, fee: Decimal) -> Decimal:
        """Calculate forty percent commission from a fee."""
        return (fee * Decimal("0.40")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
