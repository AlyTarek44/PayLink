"""Notifications (FR-22, FR-23). Written first (TDD red step).

Hard case 5: the SMS provider is down when a payment completes. The payment must still
complete, the SMS is retried 3 times, then marked UNDELIVERED.
"""

import pytest
from sqlalchemy import select

from app.core.database import Base, create_db_engine, create_session_factory
from app.modules.accounts.accounts_service import AccountsService
from app.modules.notifications.models import Notification
from app.modules.notifications.providers import DeliveryError
from app.modules.notifications.publisher import NotificationPublisher
from app.modules.notifications.service import NotificationService


class FakeProvider:
    """Channel provider for tests: records messages, can be switched off."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.calls = 0
        self.down = False

    def send(self, recipient: str, message: str) -> None:
        self.calls += 1
        if self.down:
            raise DeliveryError("provider down")
        self.sent.append((recipient, message))


@pytest.fixture()
def session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = create_session_factory(engine)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture()
def customer(session):
    customer = AccountsService(session).register_customer(name="Sara", phone="01012345678")
    session.commit()
    return customer


@pytest.fixture()
def sms():
    return FakeProvider()


@pytest.fixture()
def push():
    return FakeProvider()


@pytest.fixture()
def service(session, sms, push):
    return NotificationService(session, providers={"SMS": sms, "PUSH": push})


@pytest.fixture()
def publisher(service):
    publisher = NotificationPublisher()
    publisher.subscribe(service)
    return publisher


def _payload(customer, event_id="evt-1", state="COMPLETED", reason=None):
    return {
        "event_id": event_id,
        "payment_reference": "PAY-2026-000001",
        "customer_id": customer.id,
        "state": state,
        "amount": "350.00",
        "fee": "2.50",
        "total": "352.50",
        "failure_reason": reason,
    }


def _rows(session):
    return session.scalars(select(Notification).order_by(Notification.id)).all()


def test_completion_sends_sms_and_push(publisher, session, customer, sms, push):
    publisher.publish("PAYMENT_COMPLETED", _payload(customer))

    assert sms.sent[0][0] == "01012345678"
    assert "PAY-2026-000001" in sms.sent[0][1]
    assert len(push.sent) == 1
    assert {(n.channel, n.status) for n in _rows(session)} == {("SMS", "SENT"), ("PUSH", "SENT")}


def test_failure_sms_contains_clear_reason(publisher, customer, sms):
    publisher.publish(
        "PAYMENT_FAILED", _payload(customer, state="FAILED", reason="Biller refused the payment")
    )

    assert "Biller refused the payment" in sms.sent[0][1]


def test_same_event_id_is_only_delivered_once(publisher, session, customer, sms):
    publisher.publish("PAYMENT_COMPLETED", _payload(customer))
    publisher.publish("PAYMENT_COMPLETED", _payload(customer))

    assert len(sms.sent) == 1
    assert len(_rows(session)) == 2  # one SMS row and one PUSH row


def test_observers_are_independent_one_failing_does_not_stop_the_others(customer):
    seen = []

    class Broken:
        def on_event(self, name, payload):
            raise RuntimeError("boom")

    class Good:
        def on_event(self, name, payload):
            seen.append(name)

    publisher = NotificationPublisher()
    publisher.subscribe(Broken())
    publisher.subscribe(Good())

    publisher.publish("PAYMENT_COMPLETED", _payload(customer))  # must not raise

    assert seen == ["PAYMENT_COMPLETED"]


def test_hard_case_5_sms_provider_down_payment_still_completes_then_undelivered(
    publisher, service, session, customer, sms, push
):
    sms.down = True
    payment_state = "COMPLETED"  # the payment is already committed before the event is published

    publisher.publish("PAYMENT_COMPLETED", _payload(customer))  # does not raise

    assert payment_state == "COMPLETED"
    sms_row = next(n for n in _rows(session) if n.channel == "SMS")
    assert (sms_row.status, sms_row.retry_count) == ("PENDING", 0)
    assert len(push.sent) == 1  # the push channel is unaffected

    for expected in (1, 2):
        service.process_retries()
        session.refresh(sms_row)
        assert (sms_row.status, sms_row.retry_count) == ("PENDING", expected)

    service.process_retries()
    session.refresh(sms_row)
    assert (sms_row.status, sms_row.retry_count) == ("UNDELIVERED", 3)
    assert sms.calls == 4  # first attempt + 3 retries

    service.process_retries()  # nothing left to retry
    assert sms.calls == 4
    assert len(push.sent) == 1  # delivered messages are never re-sent


def test_sms_recovers_when_provider_comes_back_during_retries(
    publisher, service, session, customer, sms
):
    sms.down = True
    publisher.publish("PAYMENT_COMPLETED", _payload(customer))
    service.process_retries()

    sms.down = False
    service.process_retries()

    sms_row = next(n for n in _rows(session) if n.channel == "SMS")
    assert (sms_row.status, sms_row.retry_count) == ("SENT", 2)
    assert len(sms.sent) == 1


def test_customer_without_phone_gets_sms_undelivered_without_retries(
    session, service, publisher, push
):
    from app.modules.accounts.models import Account

    account = Account(account_type="CUSTOMER", name="No Phone", phone=None)
    session.add(account)
    session.commit()

    publisher.publish("PAYMENT_COMPLETED", _payload(account))

    sms_row = next(n for n in _rows(session) if n.channel == "SMS")
    assert (sms_row.status, sms_row.retry_count) == ("UNDELIVERED", 0)
    assert len(push.sent) == 1


def test_processing_event_sends_push_only(publisher, session, customer, sms, push):
    publisher.publish("PAYMENT_PROCESSING", _payload(customer, state="PROCESSING"))

    assert sms.sent == []
    assert len(push.sent) == 1


def test_unknown_event_is_ignored(publisher, session, customer):
    publisher.publish("SOMETHING_ELSE", _payload(customer))

    assert _rows(session) == []
