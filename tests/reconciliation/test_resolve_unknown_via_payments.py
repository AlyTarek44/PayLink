"""Reconciliation resolves Unknown payments through PaymentService, never with raw SQL.

PaymentService.apply_biller_result is what captures or releases the wallet hold, writes the
fee income and the state history. Resolving with plain SQL would leave the customer's money
held forever.
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.payments.api import get_payment_service
from app.modules.payments.service import PaymentRequest
from app.modules.reconciliation.payment_resolver import PaymentServiceResolver
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees


@pytest.fixture()
def world():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = create_session_factory(engine)()
    seed_money_config(session)
    customer = AccountsService(session).register_customer(name="Sara", phone="01012345678")
    WalletService(session).top_up(
        account_id=customer.id, amount=Decimal("500.00"), method=TopUpMethod.SIMULATED_CARD
    )
    session.commit()
    catalog, biller = FakeCatalog(), FakeBiller()
    catalog.add_service("ELECTROCO", 1)
    biller.will_time_out()
    service = get_payment_service(
        session, fees=FakeFees(), catalog=catalog, biller=biller, notifications=_Silent()
    )
    payment = service.create_and_pay(
        PaymentRequest(
            idempotency_key="k1",
            payment_reference="PAY-2026-000009",
            customer_id=customer.id,
            service_code="ELECTROCO",
            input_values={"meter_number": "M-1"},
            amount=Decimal("350.00"),
        ),
        now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
    )
    assert payment.state.value == "Unknown"
    yield session, service, customer
    session.close()
    engine.dispose()


class _Silent:
    def publish(self, event_name, payload):
        pass


def _balance(session, customer):
    b = WalletService(session).get_balance(customer.id)
    return b.available, b.held


def test_unknown_payment_holds_the_money_before_reconciliation(world):
    session, _, customer = world

    assert _balance(session, customer) == (Decimal("147.50"), Decimal("352.50"))


def test_confirmed_by_settlement_file_captures_the_hold(world):
    session, service, customer = world

    PaymentServiceResolver(service).resolve_unknown("PAY-2026-000009", completed=True)
    session.commit()

    assert service._repository.get_by_reference("PAY-2026-000009").state.value == "Completed"
    assert _balance(session, customer) == (Decimal("147.50"), Decimal("0.00"))


def test_absent_from_settlement_file_releases_the_hold(world):
    session, service, customer = world

    PaymentServiceResolver(service).resolve_unknown("PAY-2026-000009", completed=False)
    session.commit()

    assert service._repository.get_by_reference("PAY-2026-000009").state.value in {
        "Failed",
        "Refunded",
    }
    assert _balance(session, customer) == (Decimal("500.00"), Decimal("0.00"))


def test_unknown_reference_is_ignored_not_an_error(world):
    session, service, customer = world

    PaymentServiceResolver(service).resolve_unknown("PAY-2026-NOPE", completed=True)

    assert _balance(session, customer) == (Decimal("147.50"), Decimal("352.50"))


def test_payment_that_cannot_be_resolved_stays_unknown_and_does_not_stop_the_import(world):
    session, service, customer = world
    WalletService(session).release_hold("PAY-2026-000009", "support released it by hand")
    session.commit()

    PaymentServiceResolver(service).resolve_unknown("PAY-2026-000009", completed=True)  # no raise

    assert service._repository.get_by_reference("PAY-2026-000009").state.value == "Unknown"
