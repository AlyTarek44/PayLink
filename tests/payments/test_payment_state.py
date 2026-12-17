from decimal import Decimal

import pytest

from app.modules.payments.domain.payment import (
    InvalidPaymentStateError,
    Payment,
    PaymentState,
    PaymentStateChange,
)

S = PaymentState

ALLOWED_MOVES = [
    (S.INITIATED, S.FUNDS_HELD),
    (S.INITIATED, S.REJECTED),
    (S.FUNDS_HELD, S.SENT_TO_BILLER),
    (S.SENT_TO_BILLER, S.COMPLETED),
    (S.SENT_TO_BILLER, S.FAILED),
    (S.SENT_TO_BILLER, S.UNKNOWN),
    (S.UNKNOWN, S.COMPLETED),
    (S.UNKNOWN, S.FAILED),
    (S.FAILED, S.REFUNDED),
]

FORBIDDEN_MOVES = [
    (S.INITIATED, S.COMPLETED),
    (S.FUNDS_HELD, S.COMPLETED),
    (S.SENT_TO_BILLER, S.REFUNDED),
    (S.UNKNOWN, S.REFUNDED),
    (S.FAILED, S.COMPLETED),
]

FINAL_STATES = [S.COMPLETED, S.REJECTED, S.REFUNDED]


def make_payment() -> Payment:
    return Payment(
        reference="PAY-2026-000001",
        customer_id=42,
        amount=Decimal("350.00"),
        fee=Decimal("2.50"),
    )


def payment_in(state: PaymentState) -> Payment:
    payment = make_payment()
    payment.state = state
    return payment


def test_new_payment_starts_as_initiated():
    assert make_payment().state is S.INITIATED


def test_initiated_payment_can_move_to_funds_held():
    payment = make_payment()
    payment.move_to(S.FUNDS_HELD, reason="wallet hold succeeded")
    assert payment.state is S.FUNDS_HELD


@pytest.mark.parametrize(("start", "target"), ALLOWED_MOVES)
def test_allowed_moves_from_the_contract(start, target):
    payment = payment_in(start)
    payment.move_to(target, reason="allowed by the state diagram")
    assert payment.state is target


@pytest.mark.parametrize(("start", "target"), FORBIDDEN_MOVES)
def test_forbidden_moves_are_refused_and_state_is_unchanged(start, target):
    payment = payment_in(start)
    with pytest.raises(InvalidPaymentStateError):
        payment.move_to(target, reason="not allowed")
    assert payment.state is start


@pytest.mark.parametrize("final", FINAL_STATES)
def test_final_states_accept_no_move(final):
    payment = payment_in(final)
    for target in PaymentState:
        with pytest.raises(InvalidPaymentStateError):
            payment.move_to(target, reason="payment is final")


def test_a_move_records_a_state_change():
    payment = make_payment()
    payment.move_to(S.FUNDS_HELD, reason="wallet hold succeeded")
    assert payment.history == [
        PaymentStateChange(S.INITIATED, S.FUNDS_HELD, "wallet hold succeeded")
    ]


def test_a_refused_move_records_nothing():
    payment = make_payment()
    with pytest.raises(InvalidPaymentStateError):
        payment.move_to(S.COMPLETED, reason="not allowed")
    assert payment.history == []
