from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum


class PaymentState(Enum):
    INITIATED = "Initiated"
    FUNDS_HELD = "FundsHeld"
    REJECTED = "Rejected"
    SENT_TO_BILLER = "SentToBiller"
    COMPLETED = "Completed"
    FAILED = "Failed"
    UNKNOWN = "Unknown"
    REFUNDED = "Refunded"


class InvalidPaymentStateError(Exception):
    """Raised when a payment is asked to make a move the life cycle does not allow."""


@dataclass(frozen=True)
class PaymentStateChange:
    from_state: PaymentState | None
    to_state: PaymentState
    reason: str


ALLOWED_MOVES = {
    PaymentState.INITIATED: {PaymentState.FUNDS_HELD, PaymentState.REJECTED},
    PaymentState.FUNDS_HELD: {PaymentState.SENT_TO_BILLER},
    PaymentState.SENT_TO_BILLER: {
        PaymentState.COMPLETED,
        PaymentState.FAILED,
        PaymentState.UNKNOWN,
    },
    PaymentState.UNKNOWN: {PaymentState.COMPLETED, PaymentState.FAILED},
    PaymentState.FAILED: {PaymentState.REFUNDED},
}


@dataclass
class Payment:
    reference: str
    customer_id: int
    amount: Decimal
    fee: Decimal
    state: PaymentState = PaymentState.INITIATED
    history: list[PaymentStateChange] = field(default_factory=list)

    def move_to(self, new_state: PaymentState, reason: str) -> None:
        if new_state not in ALLOWED_MOVES.get(self.state, set()):
            raise InvalidPaymentStateError(
                f"Cannot move from {self.state.value} to {new_state.value}"
            )
        self.history.append(PaymentStateChange(self.state, new_state, reason))
        self.state = new_state
