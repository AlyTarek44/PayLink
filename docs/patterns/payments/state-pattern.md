# Pattern note: State (Payment life cycle)

- **Module:** payments (`app/modules/payments/domain/payment.py`)
- **Owner:** Person B (Ali)
- **Tests:** `tests/payments/test_payment_state.py` (21 tests)

## 1. Problem

A payment moves through states (initiated, funds held, sent to the biller, completed, failed,
rejected, unknown, refunded). Only some moves are legal, and the final states must never
change. Checking this with `if` statements spread across the code makes bugs easy
(for example a payment going from Completed back to FundsHeld).

## 2. Code before

Built with TDD as separate commits (red, green, refactor are in the git history of the
`feature/payment-state` branch). This is the code after the second green commit, before the
refactor: a dictionary of allowed moves.

```python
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
```

This works and passes the 21 tests, but the rules live in one dictionary outside the states,
so each state has no behaviour of its own.

## 3. AI refactor prompt and answer

- Tool: ChatGPT
- Prompt (reconstructed; the original is in the ChatGPT chat history):

  > Here is my Payment class with a PaymentState enum and an ALLOWED_MOVES dictionary
  > (code pasted). Refactor it to the State design pattern: one class per state, each class
  > says which states can come next, and Payment.move_to delegates to the current state.
  > Do not change the tests, keep the PaymentState enum (it is stored in the database),
  > keep the history list, and do not add new rules.

- Answer: a `State` base class with one class per state, each saying which states can follow,
  and a helper that maps the enum to the state object.
- Logged in `docs/prompt-log.md`.

## 4. Critique

Good:
- The 21 tests were not changed by the refactor, so behaviour is proven the same.
- The `PaymentState` enum is kept (it is the value stored in the database).
- The `ALLOWED_MOVES` dictionary was removed, and no extra rules were added.

Weak points:
- `_state_for` builds a new object on each call with a long `match`; a dictionary registry
  (state -> object) would be simpler.
- The three final-state classes override `next_states` when the base class could already
  return an empty set.
- There is an unreachable `case _`.

## 5. Final code

See `app/modules/payments/domain/payment.py`: `PaymentState`, the `State` base class,
the state classes, `_state_for`, and `Payment.move_to`.
