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
    """Raised when a payment makes a disallowed lifecycle move."""


@dataclass(frozen=True)
class PaymentStateChange:
    from_state: PaymentState | None
    to_state: PaymentState
    reason: str


class State:
    """Describe allowed moves from a payment state."""

    def next_states(self) -> frozenset[PaymentState]:
        """Return states that may follow this state."""
        return frozenset()

    def can_move_to(self, target: PaymentState) -> bool:
        """Return whether this state allows the target."""
        return target in self.next_states()


class InitiatedState(State):
    """Represent an initiated payment."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset({PaymentState.FUNDS_HELD, PaymentState.REJECTED})


class FundsHeldState(State):
    """Represent a payment with funds held."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset({PaymentState.SENT_TO_BILLER})


class SentToBillerState(State):
    """Represent a payment sent to the biller."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset(
            {
                PaymentState.COMPLETED,
                PaymentState.FAILED,
                PaymentState.UNKNOWN,
            }
        )


class UnknownState(State):
    """Represent a payment with an unknown outcome."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset({PaymentState.COMPLETED, PaymentState.FAILED})


class FailedState(State):
    """Represent a failed payment."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset({PaymentState.REFUNDED})


class CompletedState(State):
    """Represent a completed payment."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset()


class RejectedState(State):
    """Represent a rejected payment."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset()


class RefundedState(State):
    """Represent a refunded payment."""

    def next_states(self) -> frozenset[PaymentState]:
        return frozenset()


def _state_for(payment_state: PaymentState) -> State:
    """Return the state object for an enum state."""
    match payment_state:
        case PaymentState.INITIATED:
            return InitiatedState()
        case PaymentState.FUNDS_HELD:
            return FundsHeldState()
        case PaymentState.REJECTED:
            return RejectedState()
        case PaymentState.SENT_TO_BILLER:
            return SentToBillerState()
        case PaymentState.COMPLETED:
            return CompletedState()
        case PaymentState.FAILED:
            return FailedState()
        case PaymentState.UNKNOWN:
            return UnknownState()
        case PaymentState.REFUNDED:
            return RefundedState()
        case _:
            raise ValueError(f"Unsupported payment state: {payment_state!r}")


@dataclass
class Payment:
    reference: str
    customer_id: int
    amount: Decimal
    fee: Decimal
    state: PaymentState = PaymentState.INITIATED
    history: list[PaymentStateChange] = field(default_factory=list)

    def move_to(self, new_state: PaymentState, reason: str) -> None:
        if not _state_for(self.state).can_move_to(new_state):
            raise InvalidPaymentStateError(
                f"Cannot move from {self.state.value} to {new_state.value}"
            )
        self.history.append(PaymentStateChange(self.state, new_state, reason))
        self.state = new_state
