"""HTTP tests for the catalog endpoints (FR-6 admin, FR-7 customer browsing)."""

import pytest
from fastapi.testclient import TestClient

from app.core.database import Base, create_db_engine, create_session_factory, get_db
from app.main import app

BILLER = {
    "code": "ELECTROCO",
    "name": "ElectroCo",
    "services": [
        {
            "name": "Electricity bill",
            "category": "ELECTRICITY",
            "min_amount": "10.00",
            "max_amount": "5000.00",
            "input_fields": [{"name": "meter_number", "field_type": "METER_NUMBER"}],
        }
    ],
}


@pytest.fixture()
def client():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)

    def _db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_admin_adds_biller_and_customer_sees_it_with_input_fields(client):
    created = client.post("/api/v1/admin/billers", json=BILLER)
    assert created.status_code == 201

    listing = client.get("/api/v1/billers").json()

    assert listing["items"][0]["code"] == "ELECTROCO"
    service = listing["items"][0]["services"][0]
    assert service["min_amount"] == "10.00"
    assert service["input_fields"] == [
        {"name": "meter_number", "field_type": "METER_NUMBER", "required": True}
    ]


def test_admin_edit_and_disable_are_reflected(client):
    biller = client.post("/api/v1/admin/billers", json=BILLER).json()
    service_id = biller["services"][0]["id"]

    client.patch(f"/api/v1/admin/billers/{biller['id']}", json={"name": "ElectroCo Egypt"})
    client.patch(f"/api/v1/admin/services/{service_id}", json={"max_amount": "9000.00"})
    listing = client.get("/api/v1/billers").json()["items"]
    assert listing[0]["name"] == "ElectroCo Egypt"
    assert listing[0]["services"][0]["max_amount"] == "9000.00"

    assert client.post(f"/api/v1/admin/billers/{biller['id']}/disable").status_code == 200
    assert client.get("/api/v1/billers").json()["items"] == []


def test_duplicate_code_returns_409_and_bad_limits_422(client):
    client.post("/api/v1/admin/billers", json=BILLER)
    assert client.post("/api/v1/admin/billers", json=BILLER).status_code == 409

    bad = {**BILLER, "code": "X", "services": [{**BILLER["services"][0], "max_amount": "1.00"}]}
    assert client.post("/api/v1/admin/billers", json=bad).status_code == 422


def test_admin_change_is_audited(client):
    client.post("/api/v1/admin/billers", json={**BILLER, "who": "admin:7"})

    records = client.get("/api/v1/audit/records").json()

    assert any(
        r["action"] == "ADMIN_ADD_BILLER" and r["who"] == "admin:7" for r in records["items"]
    )
