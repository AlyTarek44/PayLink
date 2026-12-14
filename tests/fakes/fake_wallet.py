"""In-memory wallet fake for payment tests."""

from decimal import Decimal
from typing import Literal

from app.modules.payments.types import Hold


class InsufficientFundsError(RuntimeError):
    """Raised when a customer cannot cover a hold."""


FailureMethod = Literal[
    "hold_funds",
    "capture_hold",
    "release_hold",
    "transfer_commission",
]
HoldState = Literal["held", "captured", "released"]


class FakeWallet:
    """A small in-memory implementation of the wallet port."""

    def __init__(self) -> None:
        self.balances: dict[int, Decimal] = {}
        self.holds: dict[str, Hold] = {}
        self.hold_states: dict[str, HoldState] = {}
        self.commissions: dict[str, Decimal] = {}
        self.fee_income: dict[str, Decimal] = {}
        self.calls: list[dict[str, object]] = []
        self._hold_customers: dict[str, int] = {}
        self._fail_next_methods: set[FailureMethod] = set()

    def set_balance(self, customer_id: int, amount: Decimal) -> None:
        """Set a customer's available balance."""
        self.balances[customer_id] = amount

    def fail_next(self, method: FailureMethod) -> None:
        """Make the next call of a supported method fail."""
        self._fail_next_methods.add(method)

    def hold_funds(self, customer_id: int, payment_reference: str, amount: Decimal) -> Hold:
        """Reserve funds once for a payment reference."""
        self._record(
            "hold_funds",
            customer_id=customer_id,
            payment_reference=payment_reference,
            amount=amount,
        )
        self._raise_if_scheduled("hold_funds")

        existing = self.holds.get(payment_reference)
        if existing is not None:
            return existing

        balance = self.balances.get(customer_id, Decimal("0"))
        if balance < amount:
            raise InsufficientFundsError(
                f"Customer {customer_id} has insufficient funds for {payment_reference}"
            )

        hold = Hold(payment_reference=payment_reference, amount=amount)
        self.balances[customer_id] = balance - amount
        self.holds[payment_reference] = hold
        self.hold_states[payment_reference] = "held"
        self._hold_customers[payment_reference] = customer_id
        return hold

    def capture_hold(self, payment_reference: str) -> None:
        """Capture a hold once."""
        self._record("capture_hold", payment_reference=payment_reference)
        self._raise_if_scheduled("capture_hold")
        if self.hold_states.get(payment_reference) == "held":
            self.hold_states[payment_reference] = "captured"

    def release_hold(self, payment_reference: str, reason: str) -> None:
        """Release a hold once and return its funds."""
        self._record("release_hold", payment_reference=payment_reference, reason=reason)
        self._raise_if_scheduled("release_hold")
        if self.hold_states.get(payment_reference) != "held":
            return

        hold = self.holds[payment_reference]
        customer_id = self._hold_customers[payment_reference]
        self.balances[customer_id] = self.balances.get(customer_id, Decimal("0")) + hold.amount
        self.hold_states[payment_reference] = "released"

    def transfer_commission(self, payment_reference: str, agent_id: int, amount: Decimal) -> None:
        """Record a commission transfer."""
        self._record(
            "transfer_commission",
            payment_reference=payment_reference,
            agent_id=agent_id,
            amount=amount,
        )
        self._raise_if_scheduled("transfer_commission")
        if payment_reference not in self.commissions:
            self.commissions[payment_reference] = amount

    def credit_fee_income(self, payment_reference: str, amount: Decimal) -> None:
        """Record fee income."""
        self._record("credit_fee_income", payment_reference=payment_reference, amount=amount)
        if payment_reference not in self.fee_income:
            self.fee_income[payment_reference] = amount

    def _record(self, method: str, **arguments: object) -> None:
        self.calls.append({"method": method, **arguments})

    def _raise_if_scheduled(self, method: FailureMethod) -> None:
        if method in self._fail_next_methods:
            self._fail_next_methods.remove(method)
            raise RuntimeError(f"Injected failure in {method}")
