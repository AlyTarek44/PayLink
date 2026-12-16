"""API integration tests for Money Core REST endpoints (Accounts, Wallet, Fees, Audit)."""

import pytest
from fastapi.testclient import TestClient

from app.core.database import Base, create_db_engine, create_session_factory, get_db
from app.core.seed import seed_money_config
from app.main import app


@pytest.fixture()
def client():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as seed_session:
        seed_money_config(seed_session)
        seed_session.commit()

    def _override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_customer_lifecycle_wallet_topup_balance_history_and_block(client: TestClient):
    r = client.post("/api/v1/customers", json={"name": "Sara", "phone": "01012345678"})
    assert r.status_code == 201
    customer = r.json()
    assert customer["verification_level"] == "BASIC"
    cid = customer["id"]

    dup = client.post("/api/v1/customers", json={"name": "Other", "phone": "01012345678"})
    assert dup.status_code == 409

    r_agent = client.post(
        "/api/v1/agents",
        json={"name": "Ali Shop", "phone": "01087654321", "shop_name": "Ali Terminal"},
    )
    assert r_agent.status_code == 201
    aid = r_agent.json()["id"]

    r_up = client.post(f"/api/v1/customers/{cid}/upgrade", json={"who": "admin:1"})
    assert r_up.status_code == 200
    assert r_up.json()["verification_level"] == "VERIFIED"

    t1 = client.post(
        f"/api/v1/wallets/{cid}/top-ups",
        json={"amount": "300.00", "method": "SIMULATED_CARD"},
    )
    assert t1.status_code == 201
    assert t1.json()["available_balance"] == "300.00"

    t2 = client.post(
        f"/api/v1/wallets/{cid}/top-ups",
        json={"amount": "200.00", "method": "AGENT_CASH", "agent_id": aid},
    )
    assert t2.status_code == 201
    assert t2.json()["available_balance"] == "500.00"

    bal = client.get(f"/api/v1/wallets/{cid}/balance")
    assert bal.status_code == 200
    assert bal.json()["available"] == "500.00"
    assert bal.json()["held"] == "0.00"

    hist = client.get(f"/api/v1/wallets/{cid}/history")
    assert hist.status_code == 200
    assert len(hist.json()["items"]) == 2
    assert hist.json()["items"][0]["amount"] == "200.00"

    blk = client.post(
        f"/api/v1/accounts/{cid}/block",
        json={"reason": "Suspicious activity", "who": "support:1"},
    )
    assert blk.status_code == 200
    assert blk.json()["status"] == "BLOCKED"

    unblk = client.post(
        f"/api/v1/accounts/{cid}/unblock",
        json={"reason": "Cleared by support", "who": "support:1"},
    )
    assert unblk.status_code == 200
    assert unblk.json()["status"] == "ACTIVE"

    verify = client.get("/api/v1/audit/verify")
    assert verify.status_code == 200
    assert verify.json()["compliant"] is True
    assert verify.json()["total_ledger_entries"] == 2

    records = client.get("/api/v1/audit/records")
    assert records.status_code == 200
    assert len(records.json()["items"]) >= 6


def test_admin_edit_fees_limits_and_promotions_without_redeploy(client: TestClient):
    r = client.get("/api/v1/admin/fees")
    assert r.status_code == 200
    categories = {item["category"] for item in r.json()["items"]}
    assert categories == {"ELECTRICITY", "WATER", "MOBILE_TOP_UP", "INTERNET"}

    upd = client.put(
        "/api/v1/admin/fees/ELECTRICITY",
        json={"rule_type": "FIXED", "fixed_fee": "3.00", "who": "admin:1"},
    )
    assert upd.status_code == 200
    assert upd.json()["fixed_fee"] == "3.00"

    promo = client.post(
        "/api/v1/admin/promotions",
        json={
            "biller_id": 1,
            "start_date": "2026-12-01",
            "end_date": "2026-12-31",
            "who": "admin:1",
        },
    )
    assert promo.status_code == 201
    assert promo.json()["biller_id"] == 1

    limits = client.get("/api/v1/admin/limits")
    assert limits.status_code == 200
    assert len(limits.json()["items"]) == 2

    upd_limit = client.put(
        "/api/v1/admin/limits/BASIC",
        json={
            "daily_limit": "7500.00",
            "min_payment": "5.00",
            "max_payment": "10000.00",
            "who": "admin:1",
        },
    )
    assert upd_limit.status_code == 200
    assert upd_limit.json()["daily_limit"] == "7500.00"
