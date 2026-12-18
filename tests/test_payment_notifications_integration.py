"""Payments publishes to Notifications through the real wiring (get_payment_service).

The second test is hard case 5 with a real payment: the SMS provider is down, the payment is
still Completed and the money still moves, the SMS is retried 3 times, then UNDELIVERED.
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.broker.factory import build_event_publisher
from app.core.database import Base, create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.notifications.models import Notification
from app.modules.notifications.providers import DeliveryError
from app.modules.notifications.service import NotificationService
from app.modules.payments.api import get_payment_service
from app.modules.payments.service import PaymentRequest
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees


class Provider:
    def __init__(self, down=False):
        self.down, self.sent = down, []

    def send(self, recipient, message):
        if self.down:
            raise DeliveryError("down")
        self.sent.append((recipient, message))


@pytest.fixture()
def session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = create_session_factory(engine)()
    seed_money_config(db)
    db.commit()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture()
def customer(session):
    account = AccountsService(session).register_customer(name="Sara", phone="01012345678")
    WalletService(session).top_up(
        account_id=account.id, amount=Decimal("500.00"), method=TopUpMethod.SIMULATED_CARD
    )
    session.commit()
    return account


def _request(customer):
    return PaymentRequest(
        idempotency_key="key-1",
        payment_reference="PAY-2026-000001",
        customer_id=customer.id,
        service_code="ELECTROCO",
        input_values={"meter_number": "M-1"},
        amount=Decimal("350.00"),
    )


def _service(session, **kwargs):
    catalog = FakeCatalog()
    catalog.add_service("ELECTROCO", 1)
    return get_payment_service(
        session, fees=FakeFees(), catalog=catalog, biller=FakeBiller(), **kwargs
    )


def _now():
    return datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def test_default_wiring_notifies_the_customer_after_a_payment(session, customer):
    service = _service(session)  # no notifications argument: production default

    payment = service.create_and_pay(_request(customer), now=_now())

    assert payment.state.value == "Completed"
    rows = session.scalars(select(Notification)).all()
    assert {(n.channel, n.status) for n in rows} == {("SMS", "SENT"), ("PUSH", "SENT")}
    assert all("PAY-2026-000001" in n.message for n in rows)


def test_hard_case_5_with_a_real_payment_sms_down_payment_completes_then_undelivered(
    session, customer
):
    sms, push = Provider(down=True), Provider()
    providers = {"SMS": sms, "PUSH": push}
    service = _service(session, notifications=build_event_publisher(session, providers=providers))

    payment = service.create_and_pay(_request(customer), now=_now())

    assert payment.state.value == "Completed"
    balance = WalletService(session).get_balance(customer.id)
    assert (balance.available, balance.held) == (Decimal("147.50"), Decimal("0.00"))
    sms_row = session.scalars(select(Notification).where(Notification.channel == "SMS")).one()
    assert (sms_row.status, sms_row.retry_count) == ("PENDING", 0)
    assert len(push.sent) == 1

    worker = NotificationService(session, providers)
    for _ in range(3):
        worker.process_retries()
    session.refresh(sms_row)
    assert (sms_row.status, sms_row.retry_count) == ("UNDELIVERED", 3)
