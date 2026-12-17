import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.modules.billers.adapters.electroco_v2 import sign_request
from mock_billers import store
from mock_billers.main import app
from mock_billers.routers import electroco_v2

TEST_SECRET = "test-secret"
TIMESTAMP = "2026-12-10T10:15:30Z"


@pytest.fixture(autouse=True)
def clean_electroco_v2_state(monkeypatch: pytest.MonkeyPatch) -> None:
    store.reset_store()
    electroco_v2.reset_v2_state()
    monkeypatch.setattr(electroco_v2, "DEFAULT_DELAY_MS", 0)
    monkeypatch.setenv("ELECTROCO_V2_SECRET", TEST_SECRET)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _signed_headers(raw_body: str, secret: str = TEST_SECRET) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Timestamp": TIMESTAMP,
        "X-Signature": sign_request(secret, TIMESTAMP, raw_body),
    }


def _post_signed(
    client: TestClient,
    path: str,
    payload: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
):
    raw_body = json.dumps(payload, separators=(",", ":"))
    headers = _signed_headers(raw_body)
    if extra_headers:
        headers.update(extra_headers)
    return client.post(path, content=raw_body.encode("utf-8"), headers=headers)


def test_lookup_success_and_not_found(client: TestClient) -> None:
    ok_resp = _post_signed(client, "/electroco/v2/bills/lookup", {"meter_id": "123456789"})
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {
        "outcome": "OK",
        "meter_id": "123456789",
        "amount_piasters": 35000,
    }

    missing_resp = _post_signed(client, "/electroco/v2/bills/lookup", {"meter_id": "999999999"})
    assert missing_resp.status_code == 404
    assert missing_resp.json()["error_code"] == "METER_NOT_FOUND"


def test_missing_signature_returns_401(client: TestClient) -> None:
    raw_body = json.dumps({"meter_id": "123456789"}, separators=(",", ":"))
    response = client.post(
        "/electroco/v2/bills/lookup",
        content=raw_body.encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Timestamp": TIMESTAMP},
    )
    assert response.status_code == 401
    assert response.json()["outcome"] == "ERROR"
    assert response.json()["error_code"] == "INVALID_SIGNATURE"


def test_tampered_body_returns_401(client: TestClient) -> None:
    signed_body = json.dumps({"meter_id": "123456789"}, separators=(",", ":"))
    tampered_body = json.dumps({"meter_id": "987654321"}, separators=(",", ":"))
    response = client.post(
        "/electroco/v2/bills/lookup",
        content=tampered_body.encode("utf-8"),
        headers=_signed_headers(signed_body),
    )
    assert response.status_code == 401
    assert response.json()["outcome"] == "ERROR"
    assert response.json()["error_code"] == "INVALID_SIGNATURE"


def test_bad_json_after_valid_signature_returns_422(client: TestClient) -> None:
    raw_body = "{not-valid-json"
    response = client.post(
        "/electroco/v2/bills/lookup",
        content=raw_body.encode("utf-8"),
        headers=_signed_headers(raw_body),
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "INVALID_REQUEST"


def test_transaction_settled_and_reuses_shared_store(client: TestClient) -> None:
    payload = {
        "external_ref": "PAY-2026-000001",
        "meter_id": "123456789",
        "amount_piasters": 35000,
    }
    response = _post_signed(client, "/electroco/v2/transactions", payload)
    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "SETTLED"
    assert body["external_ref"] == "PAY-2026-000001"
    assert body["provider_receipt_id"] == "ECV2-900142"
    assert body["amount_piasters"] == 35000
    assert body["settled_at"].endswith("Z")

    stored = store.PAYMENTS.get("PAY-2026-000001")
    assert stored is not None
    assert stored.amount == Decimal("350.00")


def test_duplicate_external_ref_returns_stored_result(client: TestClient) -> None:
    payload = {
        "external_ref": "PAY-2026-000002",
        "meter_id": "123456789",
        "amount_piasters": 35000,
    }
    first = _post_signed(client, "/electroco/v2/transactions", payload)
    second = _post_signed(client, "/electroco/v2/transactions", payload)
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(store.PAYMENTS) == 1


def test_refused_via_header_and_magic_meter(client: TestClient) -> None:
    header_refused = _post_signed(
        client,
        "/electroco/v2/transactions",
        {
            "external_ref": "PAY-2026-000003",
            "meter_id": "123456789",
            "amount_piasters": 35000,
        },
        extra_headers={"X-Mock-Outcome": "REFUSE"},
    )
    assert header_refused.status_code == 422
    assert header_refused.json()["outcome"] == "REJECTED"
    assert header_refused.json()["external_ref"] == "PAY-2026-000003"

    magic_refused = _post_signed(
        client,
        "/electroco/v2/transactions",
        {
            "external_ref": "PAY-2026-000004",
            "meter_id": "000000422",
            "amount_piasters": 35000,
        },
    )
    assert magic_refused.status_code == 422
    assert magic_refused.json()["outcome"] == "REJECTED"


@pytest.mark.parametrize("bad_amount", [True, 350.0, "35000", 0, -100, 1_000_000_000_001, 10**30])
def test_invalid_amount_piasters_returns_422(client: TestClient, bad_amount: object) -> None:
    response = _post_signed(
        client,
        "/electroco/v2/transactions",
        {
            "external_ref": "PAY-2026-000005",
            "meter_id": "123456789",
            "amount_piasters": bad_amount,
        },
    )
    assert response.status_code == 422
    assert response.json()["error_code"] == "INVALID_AMOUNT"
    assert len(store.PAYMENTS) == 0


def test_get_transaction_pending_and_not_found(client: TestClient) -> None:
    store.save_payment(
        store.ElectroCoPayment(
            reference="PAY-2026-000006",
            meter="123456789",
            amount=Decimal("350.00"),
            status="processing",
            biller_txn_id="ECV2-900142",
            ready_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    get_headers = {
        "X-Timestamp": TIMESTAMP,
        "X-Signature": sign_request(TEST_SECRET, TIMESTAMP, ""),
    }

    pending = client.get("/electroco/v2/transactions/PAY-2026-000006", headers=get_headers)
    assert pending.status_code == 200
    assert pending.json() == {"outcome": "PENDING", "external_ref": "PAY-2026-000006"}

    missing = client.get("/electroco/v2/transactions/PAY-2026-999999", headers=get_headers)
    assert missing.status_code == 404
    assert missing.json()["outcome"] == "NOT_FOUND"
    assert missing.json()["error_code"] == "PAYMENT_NOT_RECORDED"
