"""Hard Case 3: AquaCo refuses with an error code (AQ_ERR_OVERPAY).

Contract (docs/contracts/payments.md):
- REFUSED moves SentToBiller -> Failed -> Refunded, releases the held total in the wallet,
  and then publishes PAYMENT_FAILED with failure_reason (and no fee income or commission).
"""

from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core.database import Base, create_db_engine, create_session_factory
from app.modules.accounts.accounts_service import AccountsService
from app.modules.billers.adapters.aquaco import AquaCoAdapter
from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.types import BillerRequest, BillerResponse, BillInquiry
from app.modules.fraud.chain import default_fraud_chain
from app.modules.notifications.models import PUSH, SMS
from app.modules.notifications.publisher import NotificationPublisher
from app.modules.notifications.service import NotificationService
from app.modules.payments.domain.payment import PaymentState
from app.modules.payments.idempotency import InMemoryIdempotencyStore
from app.modules.payments.repository import InMemoryPaymentRepository
from app.modules.payments.service import PaymentRequest, PaymentService
from mock_billers import aquaco_store
from mock_billers.main import app as mock_billers_app
from mock_billers.routers import aquaco as aquaco_router
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees
from tests.fakes.fake_notifications import FakeNotifications
from tests.fakes.fake_wallet import FakeWallet


class _AquaCoOverpayGateway(BillerAdapter):
    """Returns 250.00 on inquiry so the mock refuses the payment with AQ_ERR_OVERPAY."""

    def __init__(self, adapter: AquaCoAdapter) -> None:
        self._adapter = adapter

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        return Decimal("250.00")

    def pay(self, request: BillerRequest) -> BillerResponse:
        return self._adapter.pay(request)

    def query_status(self, reference: str) -> BillerResponse:
        return self._adapter.query_status(reference)


class _FakeChannelProvider:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, recipient: str, message: str) -> None:
        self.sent.append((recipient, message))


class _RecordingNotifications:
    """Fans events out to FakeNotifications and NotificationPublisher, capturing hold state."""

    def __init__(
        self,
        fake: FakeNotifications,
        publisher: NotificationPublisher,
        wallet: FakeWallet,
        reference: str,
    ) -> None:
        self._fake = fake
        self._publisher = publisher
        self._wallet = wallet
        self._reference = reference
        self.hold_state_at_publish: list[tuple[str, str | None]] = []

    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        self.hold_state_at_publish.append(
            (event_name, self._wallet.hold_states.get(self._reference))
        )
        self._fake.publish(event_name, payload)
        self._publisher.publish(event_name, payload)


@pytest.fixture(autouse=True)
def clean_aquaco_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    aquaco_store.reset_store()
    monkeypatch.setattr(aquaco_router, "DEFAULT_DELAY_MS", 0)
    yield
    aquaco_store.reset_store()


def test_hard_case_3_aquaco_refusal_fails_payment_releases_hold_and_notifies() -> None:
    starting_balance = Decimal("500.00")
    reference = "PAY-2026-AQ-REFUSE-001"
    service_code = "AQUACO"
    input_values = {"customer_number": "WTR-440192"}
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = create_session_factory(engine)()
    try:
        customer = AccountsService(session).register_customer(name="Sara", phone="01012345678")
        session.commit()

        sms = _FakeChannelProvider()
        push = _FakeChannelProvider()
        publisher = NotificationPublisher()
        publisher.subscribe(NotificationService(session, providers={SMS: sms, PUSH: push}))

        wallet = FakeWallet()
        wallet.set_balance(customer.id, starting_balance)
        catalog = FakeCatalog()
        catalog.add_service(service_code, service_id=1)
        fees = FakeFees()
        notifications = FakeNotifications()
        recording_notifications = _RecordingNotifications(
            notifications, publisher, wallet, reference
        )

        adapter = AquaCoAdapter(
            base_url="http://mock-billers:8001",
            timeout_seconds=10.0,
            client=TestClient(mock_billers_app),
        )
        gateway = _AquaCoOverpayGateway(adapter)

        service = PaymentService(
            repository=InMemoryPaymentRepository(),
            idempotency_store=InMemoryIdempotencyStore(),
            fraud_chain=default_fraud_chain(),
            wallet=wallet,
            fees=fees,
            catalog=catalog,
            biller=gateway,
            notifications=recording_notifications,
        )

        amount_due = gateway.inquire(BillInquiry(input_values=input_values))
        assert amount_due == Decimal("250.00")

        payment = service.create_and_pay(
            PaymentRequest(
                idempotency_key="idem-hc3-aquaco-001",
                payment_reference=reference,
                customer_id=customer.id,
                service_code=service_code,
                input_values=input_values,
                amount=amount_due,
                agent_id=7,
            ),
            now=now,
        )

        assert payment.state == PaymentState.REFUNDED
        assert PaymentState.FAILED in [change.to_state for change in payment.history]

        assert wallet.hold_states[reference] == "released"
        assert wallet.balances[customer.id] == starting_balance
        assert reference not in wallet.fee_income
        assert reference not in wallet.commissions

        assert notifications.names().count("PAYMENT_FAILED") == 1
        assert "PAYMENT_COMPLETED" not in notifications.names()
        failed_event = next(
            payload for name, payload in notifications.events if name == "PAYMENT_FAILED"
        )
        assert "exceeds bill balance" in str(failed_event["failure_reason"])
        assert ("PAYMENT_FAILED", "released") in recording_notifications.hold_state_at_publish

        assert len(sms.sent) == 1
        assert sms.sent[0][0] == "01012345678"
        assert "exceeds bill balance" in sms.sent[0][1]
    finally:
        session.close()
        engine.dispose()
