from datetime import datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.seed import seed_money_config
from app.main import app
from app.modules.accounts.models import Account, AccountStatus, AccountType, TopUpMethod, Wallet
from app.modules.accounts.wallet_service import WalletService
from app.modules.billers.types import BillerResult
from app.modules.catalog.service import CatalogService
from app.modules.payments.domain.payment import Payment, PaymentState
from app.modules.payments.sql_repository import SqlIdempotencyStore, SqlPaymentRepository


def _session() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
    db = factory()
    seed_money_config(db)
    return db


def _seed_payment_fixture(
    db: Session,
    *,
    customer_id: int = 7,
    balance: Decimal = Decimal("1000.00"),
) -> None:
    account = Account(
        id=customer_id,
        account_type=AccountType.CUSTOMER.value,
        name=f"Customer {customer_id}",
        status=AccountStatus.ACTIVE.value,
    )
    db.add(account)
    db.flush()
    db.add(Wallet(account_id=account.id))
    db.flush()

    WalletService(db).top_up(
        account_id=customer_id,
        amount=balance,
        method=TopUpMethod.SIMULATED_CARD,
        who="test-setup",
    )

    CatalogService(db).add_biller(
        code="AQUA_CO",
        name="Aqua Co Water",
        services=[
            {
                "name": "Water Bill",
                "category": "WATER",
                "min_amount": "1.00",
                "max_amount": "100000.00",
                "input_fields": [{"name": "account", "field_type": "string", "required": True}],
            }
        ],
    )
    db.commit()


def _client_with_session(db: Session) -> TestClient:
    def override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = override_db
    return TestClient(app)


def test_sql_repository_and_idempotency_roundtrip():
    db = _session()
    repo = SqlPaymentRepository(db)
    idem = SqlIdempotencyStore(db)
    now = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)

    payment = Payment(
        reference="PAY-SQL-1",
        customer_id=42,
        amount=Decimal("250.00"),
        fee=Decimal("5.00"),
    )
    payment.move_to(PaymentState.FUNDS_HELD, "Hold placed")
    repo.save(payment)
    from sqlalchemy import update

    from app.modules.payments.models import PaymentRecord

    db.execute(
        update(PaymentRecord)
        .where(PaymentRecord.reference == "PAY-SQL-1")
        .values(created_at=now.replace(tzinfo=None))
    )
    idem.save("idem-sql-1", "a" * 64, "PAY-SQL-1")
    db.commit()

    loaded = repo.get_by_reference("PAY-SQL-1")
    assert loaded is not None
    assert loaded.state == PaymentState.FUNDS_HELD
    assert len(loaded.history) == 1
    assert repo.spent_today(42, now) == Decimal("255.00")
    assert repo.recent_attempts(42, 3600, now) == 1
    assert idem.get("idem-sql-1", "a" * 64) == "PAY-SQL-1"


def test_payments_api_create_and_fetch(monkeypatch):
    from app.modules.billers.factory import BillerFactory
    from app.modules.billers.types import BillerResponse

    class _StubAdapter:
        def inquire(self, inquiry):
            return inquiry.amount if hasattr(inquiry, "amount") else Decimal("150.00")

        def pay(self, request):
            return BillerResponse(
                result=BillerResult.CONFIRMED,
                biller_txn_id=f"STUB-{request.payment_reference}",
            )

        def query_status(self, reference):
            return BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id=reference)

    monkeypatch.setattr(
        BillerFactory,
        "for_biller_code",
        lambda self, code: _StubAdapter(),
    )

    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    try:
        client = _client_with_session(db)
        resp = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": "api-idem-1",
                "payment_reference": "PAY-API-1",
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"customer_number": "1001"},
                "amount": "150.00",
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["reference"] == "PAY-API-1"
        assert body["state"] == "Completed"

        fetched = client.get("/api/v1/payments/PAY-API-1")
        assert fetched.status_code == 200
        assert fetched.json()["reference"] == "PAY-API-1"
    finally:
        app.dependency_overrides.clear()


def test_payments_api_404_for_missing_payment_and_biller_result():
    db = _session()
    try:
        client = _client_with_session(db)

        get_resp = client.get("/api/v1/payments/DOES-NOT-EXIST")
        assert get_resp.status_code == 404

        post_resp = client.post(
            "/api/v1/payments/DOES-NOT-EXIST/biller-result",
            json={"result": BillerResult.CONFIRMED.value},
        )
        assert post_resp.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_payments_api_idempotency_conflict_returns_409():
    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    try:
        client = _client_with_session(db)
        first = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": "shared-key-409",
                "payment_reference": "PAY-409-A",
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"customer_number": "1001"},
                "amount": "100.00",
            },
        )
        assert first.status_code == 201

        conflict = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": "shared-key-409",
                "payment_reference": "PAY-409-B",
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"customer_number": "1001"},
                "amount": "250.00",
            },
        )
        assert conflict.status_code == 409
    finally:
        app.dependency_overrides.clear()


def test_payments_api_apply_biller_result_transitions_payment():
    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    WalletService(db).hold_funds(7, "PAY-RECON-1", Decimal("120.00"))
    repo = SqlPaymentRepository(db)
    payment = Payment(
        reference="PAY-RECON-1",
        customer_id=7,
        amount=Decimal("120.00"),
        fee=Decimal("0.00"),
    )
    payment.move_to(PaymentState.FUNDS_HELD, "Hold placed")
    payment.move_to(PaymentState.SENT_TO_BILLER, "Sent")
    payment.move_to(PaymentState.UNKNOWN, "NO_ANSWER")
    repo.save(payment)
    db.commit()

    try:
        client = _client_with_session(db)
        resp = client.post(
            "/api/v1/payments/PAY-RECON-1/biller-result",
            json={
                "result": BillerResult.CONFIRMED.value,
                "biller_txn_id": "EXT-TXN-999",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["state"] == "Completed"
    finally:
        app.dependency_overrides.clear()
