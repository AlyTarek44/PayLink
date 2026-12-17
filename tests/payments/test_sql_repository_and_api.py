from datetime import datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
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
    return factory()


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
    repo.record_attempt(42, now)
    idem.save("idem-sql-1", "a" * 64, "PAY-SQL-1")
    db.commit()

    loaded = repo.get_by_reference("PAY-SQL-1")
    assert loaded is not None
    assert loaded.state == PaymentState.FUNDS_HELD
    assert len(loaded.history) == 1
    assert repo.spent_today(42, now) == Decimal("250.00")
    assert repo.recent_attempts(42, 3600, now) == 1
    assert idem.get("idem-sql-1", "a" * 64) == "PAY-SQL-1"


def test_payments_api_create_and_fetch():
    db = _session()

    def override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        resp = client.post(
            "/api/v1/payments",
            json={
                "idempotency_key": "api-idem-1",
                "payment_reference": "PAY-API-1",
                "customer_id": 7,
                "service_code": "AQUA_CO",
                "input_values": {"account": "1001"},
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
