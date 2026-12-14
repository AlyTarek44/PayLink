from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from mock_billers import store
from mock_billers.main import app
from mock_billers.routers import electroco


@pytest.fixture(autouse=True)
def clean_electroco_state(monkeypatch: pytest.MonkeyPatch) -> None:
    store.reset_store()
    monkeypatch.setattr(electroco, "DEFAULT_DELAY_MS", 0)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def test_inquiry_success(client: TestClient) -> None:
    response = client.post("/electroco/v1/inquiries", json={"meter_number": "123456789"})
    assert response.status_code == 200
    assert response.json() == {
        "status": "success",
        "meter_number": "123456789",
        "amount_egp": "350.00",
        "currency": "EGP",
    }


def test_inquiry_meter_not_found(client: TestClient) -> None:
    response = client.post("/electroco/v1/inquiries", json={"meter_number": "999999999"})
    assert response.status_code == 404
    assert response.json() == {
        "status": "error",
        "error_code": "METER_NOT_FOUND",
        "message": "No active electricity account found for meter 999999999",
    }


def test_payment_confirmed(client: TestClient) -> None:
    payload = {
        "payment_reference": "PAY-2026-000001",
        "meter_number": "123456789",
        "amount_egp": "350.00",
        "currency": "EGP",
    }
    response = client.post("/electroco/v1/payments", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["payment_reference"] == "PAY-2026-000001"
    assert body["biller_txn_id"].startswith("EC-")
    assert len(body["biller_txn_id"]) == 17
    assert body["meter_number"] == "123456789"
    assert body["amount_egp"] == "350.00"
    assert body["currency"] == "EGP"
    assert body["confirmed_at"].endswith("Z")


def test_payment_duplicate_reference_returns_stored_result(client: TestClient) -> None:
    payload = {
        "payment_reference": "PAY-2026-000002",
        "meter_number": "123456789",
        "amount_egp": "350.00",
        "currency": "EGP",
    }
    first = client.post("/electroco/v1/payments", json=payload)
    second = client.post("/electroco/v1/payments", json=payload)
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(store.PAYMENTS) == 1


def test_payment_refused_via_header(client: TestClient) -> None:
    payload = {
        "payment_reference": "PAY-2026-000003",
        "meter_number": "123456789",
        "amount_egp": "350.00",
        "currency": "EGP",
    }
    response = client.post(
        "/electroco/v1/payments",
        json=payload,
        headers={"X-Mock-Outcome": "REFUSE"},
    )
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "payment_reference": "PAY-2026-000003",
        "error_code": "BILL_ALREADY_PAID",
        "message": "Invoice for meter 123456789 has already been settled",
    }

    requery = client.get("/electroco/v1/payments/PAY-2026-000003")
    assert requery.status_code == 200
    assert requery.json() == {
        "status": "refused",
        "payment_reference": "PAY-2026-000003",
        "error_code": "BILL_ALREADY_PAID",
        "message": "Payment was rejected by ElectroCo billing engine",
    }


def test_payment_refused_via_magic_meter(client: TestClient) -> None:
    payload = {
        "payment_reference": "PAY-2026-000004",
        "meter_number": "000000422",
        "amount_egp": "350.00",
        "currency": "EGP",
    }
    response = client.post("/electroco/v1/payments", json=payload)
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "payment_reference": "PAY-2026-000004",
        "error_code": "BILL_ALREADY_PAID",
        "message": "Invoice for meter 000000422 has already been settled",
    }


def test_payment_timeout_magic_meter_then_confirmed_on_get(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(electroco, "MAGIC_TIMEOUT_DELAY_MS", 5)
    payload = {
        "payment_reference": "PAY-2026-000005",
        "meter_number": "000000012",
        "amount_egp": "350.00",
        "currency": "EGP",
    }
    post_response = client.post("/electroco/v1/payments", json=payload)
    assert post_response.status_code == 200
    assert post_response.json()["status"] == "confirmed"

    get_response = client.get("/electroco/v1/payments/PAY-2026-000005")
    assert get_response.status_code == 200
    assert get_response.json() == post_response.json()


def test_get_payment_not_found(client: TestClient) -> None:
    response = client.get("/electroco/v1/payments/PAY-2026-999999")
    assert response.status_code == 404
    assert response.json() == {
        "status": "not_found",
        "payment_reference": "PAY-2026-999999",
        "error_code": "PAYMENT_NOT_RECORDED",
        "message": "No payment recorded for reference PAY-2026-999999",
    }


def test_get_payment_processing_while_future_ready_at(client: TestClient) -> None:
    store.save_payment(
        store.ElectroCoPayment(
            reference="PAY-2026-000006",
            meter="123456789",
            amount=Decimal("350.00"),
            status="processing",
            biller_txn_id="EC-20261215-00001",
            ready_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    response = client.get("/electroco/v1/payments/PAY-2026-000006")
    assert response.status_code == 200
    assert response.json() == {
        "status": "processing",
        "payment_reference": "PAY-2026-000006",
    }


def test_payment_invalid_amount_returns_422(client: TestClient) -> None:
    payload = {
        "payment_reference": "PAY-2026-000007",
        "meter_number": "123456789",
        "amount_egp": "abc",
        "currency": "EGP",
    }
    response = client.post("/electroco/v1/payments", json=payload)
    assert response.status_code == 422
    assert len(store.PAYMENTS) == 0
