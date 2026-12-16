from decimal import Decimal

from app.modules.payments.domain.payment import Payment, PaymentState


def make_payment() -> Payment:
    return Payment(
        reference="PAY-2026-000001",
        customer_id=42,
        amount=Decimal("350.00"),
        fee=Decimal("2.50"),
    )


def test_new_payment_starts_as_initiated():
    payment = make_payment()
    assert payment.state is PaymentState.INITIATED


def test_initiated_payment_can_move_to_funds_held():
    payment = make_payment()
    payment.move_to(PaymentState.FUNDS_HELD, reason="wallet hold succeeded")
    assert payment.state is PaymentState.FUNDS_HELD
