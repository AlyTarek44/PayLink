"""A payment is stored with the id of the service it paid, not a fixed service 1.

Reconciliation groups payments by biller through payment.service_id, so a wrong value
makes every biller's settlement file compare against the wrong payments.
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.payments.api import get_payment_service
from app.modules.payments.models import PaymentRecord
from app.modules.payments.service import PaymentRequest
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees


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


def _pay(session, service_code, reference, customer_id):
    catalog = FakeCatalog()
    catalog.add_service("ELECTROCO", 3)
    catalog.add_service("AQUACO", 7)
    service = get_payment_service(session, fees=FakeFees(), catalog=catalog, biller=FakeBiller())
    return service.create_and_pay(
        PaymentRequest(
            idempotency_key=f"key-{reference}",
            payment_reference=reference,
            customer_id=customer_id,
            service_code=service_code,
            input_values={"meter_number": "M-1"},
            amount=Decimal("100.00"),
        ),
        now=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
    )


def _stored_service_ids(session):
    rows = session.scalars(select(PaymentRecord).order_by(PaymentRecord.id)).all()
    return {r.reference: r.service_id for r in rows}


def test_each_payment_is_stored_with_its_own_service_id(session):
    customer = AccountsService(session).register_customer(name="Test Customer", phone="01011112222")
    WalletService(session).top_up(
        account_id=customer.id, amount=Decimal("500.00"), method=TopUpMethod.SIMULATED_CARD
    )
    session.commit()

    _pay(session, "ELECTROCO", "PAY-2026-000001", customer.id)
    _pay(session, "AQUACO", "PAY-2026-000002", customer.id)
    session.commit()

    assert _stored_service_ids(session) == {"PAY-2026-000001": 3, "PAY-2026-000002": 7}
