"""SQL adapter over the payment table, and the reconciliation HTTP endpoints (TDD red step)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.database import get_db
from app.main import app
from app.modules.reconciliation.sql_gateway import SqlPaymentGateway

ROOT = Path(__file__).resolve().parents[2]
CSV = (
    "payment_reference,amount,biller_reference,settled_at\n"
    "PAY-2026-000005,200.00,EC-5,2026-12-10T10:00:00Z\n"
)


@pytest.fixture()
def factory(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'recon.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO account (id, account_type, name, phone, status) "
                "VALUES (1, 'CUSTOMER', 'Sara', '010', 'ACTIVE')"
            )
        )
        conn.execute(
            text("INSERT INTO biller (id, code, name, status) VALUES (1,'ELECTROCO','E','ACTIVE')")
        )
        conn.execute(
            text("INSERT INTO biller (id, code, name, status) VALUES (2,'AQUACO','A','ACTIVE')")
        )
        for sid, bid in ((1, 1), (2, 2)):
            conn.execute(
                text(
                    "INSERT INTO biller_service (id, biller_id, name, category, min_amount, "
                    "max_amount, status) "
                    f"VALUES ({sid},{bid},'S','WATER',1,9999,'ACTIVE')"
                )
            )
        rows = [
            (1, "PAY-2026-000005", 1, "200.00", "Failed"),
            (2, "PAY-2026-000006", 1, "50.00", "Unknown"),
            (3, "PAY-2026-000007", 2, "70.00", "Completed"),
        ]
        for pid, ref, sid, amount, state in rows:
            conn.execute(
                text(
                    "INSERT INTO payment (id, reference, customer_id, service_id, amount, fee, "
                    "state, created_at) "
                    f"VALUES ({pid},'{ref}',1,{sid},{amount},2.50,'{state}','2026-12-10 09:00:00')"
                )
            )
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def test_gateway_lists_only_the_billers_payments_for_that_day(factory):
    with factory() as session:
        payments = SqlPaymentGateway(session).payments_for(1, date(2026, 12, 10))

    assert sorted(p.reference for p in payments) == ["PAY-2026-000005", "PAY-2026-000006"]
    failed = next(p for p in payments if p.state == "Failed")
    assert failed.amount == Decimal("200.00") and failed.payment_id == 1


def test_gateway_other_day_is_empty(factory):
    with factory() as session:
        assert SqlPaymentGateway(session).payments_for(1, date(2026, 12, 11)) == []


def test_resolve_unknown_updates_state_and_writes_history(factory):
    with factory() as session:
        SqlPaymentGateway(session).resolve_unknown("PAY-2026-000006", completed=True)
        session.commit()
        state = session.execute(text("SELECT state FROM payment WHERE id = 2")).scalar_one()
        history = session.execute(
            text("SELECT from_state, to_state FROM payment_state_change WHERE payment_id = 2")
        ).all()

    assert state == "Completed"
    assert [tuple(h) for h in history] == [("Unknown", "Completed")]


def test_api_import_flags_hard_case_7_and_support_can_mark_reviewed(factory):
    def _db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _db
    try:
        client = TestClient(app)
        response = client.post(
            "/api/v1/admin/reconciliation/settlements",
            json={"biller_code": "ELECTROCO", "business_date": "2026-12-10", "csv": CSV},
        )
        assert response.status_code == 201
        report = response.json()
        flagged = [d for d in report["differences"] if d["type"] == "FAILED_BUT_IN_FILE"]
        assert [d["payment_reference"] for d in flagged] == ["PAY-2026-000005"]
        assert flagged[0]["reviewed"] is False

        reviewed = client.post(
            f"/api/v1/admin/reconciliation/differences/{flagged[0]['id']}/review",
            json={"who": "support:3"},
        )
        assert reviewed.status_code == 200 and reviewed.json()["reviewed"] is True

        fetched = client.get(f"/api/v1/admin/reconciliation/reports/{report['id']}").json()
        assert fetched["differences"][0]["reviewed_by"] == "support:3"
        # PAY-2026-000006 was Unknown and absent from the file -> resolved to Failed.
        assert report["resolved_unknown"] == 1
        assert (
            client.post(
                "/api/v1/admin/reconciliation/settlements",
                json={"biller_code": "NOPE", "business_date": "2026-12-10", "csv": CSV},
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()
