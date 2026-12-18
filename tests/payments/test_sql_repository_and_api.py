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
from app.modules.billers.types import BillerResponse, BillerResult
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
        # 201 when the biller answers, 202 while it is unreachable (no mock biller here).
        assert first.status_code in {201, 202}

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


class _ScriptedAdapter:
    """Answers each payment with the next scripted result."""

    def __init__(self, *responses: BillerResponse) -> None:
        self._responses = list(responses)

    def inquire(self, inquiry):
        return Decimal("150.00")

    def pay(self, request):
        return self._responses.pop(0)

    def query_status(self, reference):
        return BillerResponse(result=BillerResult.NO_ANSWER)


def _pay(client: TestClient, key: str, reference: str, amount: str = "150.00"):
    return client.post(
        "/api/v1/payments",
        json={
            "idempotency_key": key,
            "payment_reference": reference,
            "customer_id": 7,
            "service_code": "AQUA_CO",
            "input_values": {"customer_number": "1001"},
            "amount": amount,
        },
    )


def test_payments_api_status_codes_and_reasons(monkeypatch):
    from app.modules.billers.factory import BillerFactory

    adapter = _ScriptedAdapter(
        BillerResponse(result=BillerResult.NO_ANSWER),
        BillerResponse(result=BillerResult.REFUSED, failure_reason="AQ_ERR_OVERPAY"),
    )
    monkeypatch.setattr(BillerFactory, "for_biller_code", lambda self, code: adapter)
    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    try:
        client = _client_with_session(db)

        pending = _pay(client, "codes-1", "PAY-CODES-1")
        assert pending.status_code == 202
        assert pending.json()["state"] == "Unknown"
        assert Decimal(pending.json()["total"]) == Decimal("152.50")

        replay = _pay(client, "codes-1", "PAY-CODES-1")
        assert replay.status_code == 200
        assert replay.json() == pending.json()

        refused = _pay(client, "codes-2", "PAY-CODES-2")
        assert refused.status_code == 201
        assert refused.json()["state"] == "Refunded"
        assert refused.json()["failure_reason"] == "AQ_ERR_OVERPAY"

        rejected = _pay(client, "codes-3", "PAY-CODES-3", amount="1.00")
        assert rejected.status_code == 201
        assert rejected.json()["state"] == "Rejected"
        assert rejected.json()["rejection_reason"] == "BELOW_MINIMUM"
    finally:
        app.dependency_overrides.clear()


def test_payments_api_refuses_when_limits_are_not_configured():
    from sqlalchemy import delete, func, select

    from app.modules.accounts.models import LimitPolicy
    from app.modules.payments.models import PaymentRecord

    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    db.execute(delete(LimitPolicy))
    db.commit()
    try:
        client = _client_with_session(db)

        response = _pay(client, "no-limits-1", "PAY-NO-LIMITS-1")

        assert response.status_code == 503
        assert response.json()["error"] == "POLICY_NOT_CONFIGURED"
        assert db.scalar(select(func.count()).select_from(PaymentRecord)) == 0
    finally:
        app.dependency_overrides.clear()


def test_payments_api_unknown_customer_is_404():
    db = _session()
    try:
        client = _client_with_session(db)

        response = _pay(client, "ghost-1", "PAY-GHOST-1")

        assert response.status_code == 404
        assert response.json()["error"] == "ACCOUNT_NOT_FOUND"
    finally:
        app.dependency_overrides.clear()


def test_payments_api_inquiry_returns_fee_total_and_biller_amount(monkeypatch):
    from app.modules.billers.factory import BillerFactory

    adapter = _ScriptedAdapter()
    monkeypatch.setattr(BillerFactory, "for_biller_code", lambda self, code: adapter)
    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    try:
        client = _client_with_session(db)

        response = client.post(
            "/api/v1/payments/inquiry",
            json={
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"customer_number": "1001"},
                "amount": 150,
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["amount_due"] == "150.00"
        assert Decimal(body["fee"]) == Decimal("2.50")
        assert Decimal(body["total"]) == Decimal("152.50")
        assert Decimal(body["biller_amount"]) == Decimal("150.00")
    finally:
        app.dependency_overrides.clear()


def test_payments_api_amount_is_normalised_to_two_decimals(monkeypatch):
    from app.modules.billers.factory import BillerFactory

    adapter = _ScriptedAdapter(BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="AQ-1"))
    monkeypatch.setattr(BillerFactory, "for_biller_code", lambda self, code: adapter)
    db = _session()
    _seed_payment_fixture(db, customer_id=7, balance=Decimal("1000.00"))
    try:
        client = _client_with_session(db)

        three_places = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": "money-1",
                "payment_reference": "PAY-MONEY-1",
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"customer_number": "1001"},
                "amount": "150.005",
            },
        )
        whole_number = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": "money-2",
                "payment_reference": "PAY-MONEY-2",
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"customer_number": "1001"},
                "amount": 150,
            },
        )

        assert three_places.status_code == 422
        assert whole_number.status_code == 201
        assert whole_number.json()["amount"] == "150.00"
    finally:
        app.dependency_overrides.clear()
