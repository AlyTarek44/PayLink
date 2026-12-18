"""The velocity block length comes from configuration, not from code (FR-19, FR-24).

Brief section 2.6: more than 5 payments in 60 seconds blocks the account for 10 minutes, and
these numbers live in configuration. Person A seeds them in ``velocity_policy``.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import Base, create_db_engine, create_session_factory, get_db
from app.core.seed import seed_money_config
from app.main import app
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import Account, TopUpMethod, VelocityPolicy
from app.modules.accounts.wallet_service import WalletService
from app.modules.billers.factory import BillerFactory
from app.modules.billers.types import BillerResponse, BillerResult
from app.modules.catalog.service import CatalogService
from app.modules.fraud.chain import default_fraud_chain
from app.modules.payments.api import _resolve_account_policies
from app.modules.payments.domain.payment import PaymentState
from app.modules.payments.idempotency import InMemoryIdempotencyStore
from app.modules.payments.repository import InMemoryPaymentRepository
from app.modules.payments.service import PaymentRequest, PaymentService
from app.modules.payments.types import RejectionReason
from tests.fakes.fake_account_block import FakeAccountBlock
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees
from tests.fakes.fake_wallet import FakeWallet

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def test_velocity_block_uses_the_configured_minutes_not_a_hardcoded_10():
    account_block = FakeAccountBlock()
    wallet = FakeWallet()
    wallet.set_balance(10, Decimal("1000.00"))
    catalog = FakeCatalog()
    catalog.add_service("ELECTROCO", 1)
    service = PaymentService(
        repository=InMemoryPaymentRepository(),
        idempotency_store=InMemoryIdempotencyStore(),
        fraud_chain=default_fraud_chain(),
        wallet=wallet,
        fees=FakeFees(),
        catalog=catalog,
        biller=FakeBiller(),
        account_block=account_block,
    )

    payments = []
    for number in range(6):
        payments.append(
            service.create_and_pay(
                PaymentRequest(
                    idempotency_key=f"vel-key-{number}",
                    payment_reference=f"PAY-VEL-{number}",
                    customer_id=10,
                    service_code="ELECTROCO",
                    input_values={"meter_number": "123456789"},
                    amount=Decimal("10.00"),
                    max_payments=5,
                    velocity_window_seconds=60,
                    velocity_block_minutes=25,
                ),
                now=NOW + timedelta(seconds=number),
            )
        )

    assert [p.state for p in payments[:5]] == [PaymentState.COMPLETED] * 5
    assert payments[5].state == PaymentState.REJECTED
    assert payments[5].history[-1].reason == RejectionReason.VELOCITY_EXCEEDED.value
    reason, blocked_until = account_block.blocks[10]
    assert reason == RejectionReason.VELOCITY_EXCEEDED.value
    assert blocked_until == NOW + timedelta(seconds=5) + timedelta(minutes=25)


@pytest.fixture()
def db():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = create_session_factory(engine)()
    seed_money_config(session)
    session.commit()
    try:
        yield session
    finally:
        app.dependency_overrides.clear()
        session.close()
        engine.dispose()


def _customer_with_water_biller(db: Session) -> int:
    account = AccountsService(db).register_customer(name="Sara", phone="01012345678")
    WalletService(db).top_up(
        account_id=account.id, amount=Decimal("1000.00"), method=TopUpMethod.SIMULATED_CARD
    )
    CatalogService(db).add_biller(
        code="AQUA_CO",
        name="Aqua Co Water",
        services=[
            {
                "name": "Water Bill",
                "category": "WATER",
                "min_amount": "5.00",
                "max_amount": "10000.00",
                "input_fields": [{"name": "account", "field_type": "string", "required": True}],
            }
        ],
    )
    db.commit()
    return account.id


def _set_block_minutes(db: Session, minutes: int) -> None:
    policy = db.scalar(select(VelocityPolicy))
    policy.block_minutes = minutes
    db.commit()


class _ConfirmingAdapter:
    def inquire(self, inquiry):
        return Decimal("10.00")

    def pay(self, request):
        return BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="AQ-1")

    def query_status(self, reference):
        return BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="AQ-1")


def test_api_velocity_breach_blocks_the_account_for_the_configured_minutes(db, monkeypatch):
    monkeypatch.setattr(BillerFactory, "for_biller_code", lambda self, code: _ConfirmingAdapter())
    customer_id = _customer_with_water_biller(db)
    _set_block_minutes(db, 25)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    states = []
    before = datetime.now(timezone.utc)
    for number in range(7):
        response = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": f"api-vel-{number}",
                "payment_reference": f"PAY-API-VEL-{number}",
                "customer_id": customer_id,
                "service_code": "AQUA_CO",
                "input_values": {"account": "1001"},
                "amount": "10.00",
            },
        )
        assert response.status_code == 201
        states.append(response.json()["state"])
    after = datetime.now(timezone.utc)

    assert states == ["Completed"] * 5 + ["Rejected", "Rejected"]
    sixth = client.get("/api/v1/payments/PAY-API-VEL-5/history").json()
    seventh = client.get("/api/v1/payments/PAY-API-VEL-6/history").json()
    assert sixth[-1]["reason"] == RejectionReason.VELOCITY_EXCEEDED.value
    assert seventh[-1]["reason"] == RejectionReason.ACCOUNT_BLOCKED.value

    account = db.get(Account, customer_id)
    blocked_until = account.blocked_until.replace(tzinfo=timezone.utc)
    assert before + timedelta(minutes=25) <= blocked_until <= after + timedelta(minutes=25)


def test_policies_read_block_minutes_and_the_block_ends_by_itself(db):
    customer_id = _customer_with_water_biller(db)
    _set_block_minutes(db, 25)
    AccountsService(db).block_account(customer_id, "VELOCITY_EXCEEDED", NOW + timedelta(minutes=25))
    db.commit()

    during = _resolve_account_policies(db, customer_id, NOW + timedelta(minutes=24))
    later = _resolve_account_policies(db, customer_id, NOW + timedelta(minutes=26))

    assert during.velocity_block_minutes == 25
    assert during.max_payments == 5
    assert during.velocity_window_seconds == 60
    assert during.is_blocked is True
    assert later.is_blocked is False
