from dataclasses import dataclass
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


@dataclass
class Payment:
    reference: str
    customer_id: int
    amount: Decimal
    fee: Decimal
    state: PaymentState = PaymentState.INITIATED

    def move_to(self, new_state: PaymentState, reason: str) -> None:
        self.state = new_state
