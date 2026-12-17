from collections.abc import Generator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mock_billers.routers import topupnet as topupnet_router
from mock_billers.topupnet_store import create_topup, reset_store


def valid_topup_body(
    payment_reference: str = "PAY-2026-000003",
    phone_number: str = "01012345678",
    amount_egp: str = "100.00",
) -> dict[str, str]:
    return {
        "payment_reference": payment_reference,
        "phone_number": phone_number,
        "amount_egp": amount_egp,
        "currency": "EGP",
        "callback_url": "http://api:8000/api/v1/callbacks/topupnet",
    }


@pytest.fixture
def sent_callbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[list[dict[str, Any]], None, None]:
    reset_store()
    recorded: list[dict[str, Any]] = []

    def fake_send_callback(url: str, token: str, payload: dict[str, Any]) -> None:
        recorded.append({"url": url, "token": token, "payload": payload})

    monkeypatch.setenv("TOPUPNET_CALLBACK_TOKEN", "test-topupnet-token")
    monkeypatch.setattr(topupnet_router, "CALLBACK_DELAY_MS", 0)
    monkeypatch.setattr(topupnet_router, "DUPLICATE_GAP_MS", 0)
    monkeypatch.setattr(topupnet_router, "send_callback", fake_send_callback)
    yield recorded
    reset_store()


@pytest.fixture
def client(sent_callbacks: list[dict[str, Any]]) -> TestClient:
    app = FastAPI()
    app.include_router(topupnet_router.router)
    return TestClient(app)


def test_inquiry_valid_phone_returns_active(client: TestClient) -> None:
    response = client.post(
        "/topupnet/v1/inquiries",
        json={"phone_number": "01012345678"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "status": "active",
        "phone_number": "01012345678",
        "operator": "TopUpNet-EG",
        "currency": "EGP",
    }


@pytest.mark.parametrize("bad_phone", ["02012345678", "01012345", "010123456789", ""])
def test_inquiry_invalid_phone_returns_404(client: TestClient, bad_phone: str) -> None:
    response = client.post(
        "/topupnet/v1/inquiries",
        json={"phone_number": bad_phone},
    )
    assert response.status_code == 404
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "INVALID_MSISDN"


def test_topup_is_accepted_and_callback_is_sent(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    response = client.post("/topupnet/v1/topups", json=valid_topup_body())
    assert response.status_code == 202
    assert response.json()["status"] == "accepted"
    assert response.json()["biller_txn_id"] == "TUN-7749201"
    assert len(sent_callbacks) == 1
    assert sent_callbacks[0]["token"] == "test-topupnet-token"
    assert sent_callbacks[0]["payload"]["status"] == "success"
    assert sent_callbacks[0]["payload"]["amount_egp"] == "100.00"
    assert sent_callbacks[0]["payload"]["reason"] is None


def test_mock_callback_count_header_sends_two_success_callbacks(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    response = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(),
        headers={"X-Mock-Callback-Count": "2"},
    )
    assert response.status_code == 202
    assert len(sent_callbacks) == 2
    assert all(cb["payload"]["status"] == "success" for cb in sent_callbacks)


def test_hard_case_duplicate_phone_sends_two_success_callbacks(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    response = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(phone_number="01000000002"),
    )
    assert response.status_code == 202
    assert len(sent_callbacks) == 2
    assert all(cb["payload"]["status"] == "success" for cb in sent_callbacks)


def test_barred_phone_sends_failed_callback_with_token(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    response = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(phone_number="01000000099"),
    )
    assert response.status_code == 202
    assert len(sent_callbacks) == 1
    assert sent_callbacks[0]["token"] == "test-topupnet-token"
    assert sent_callbacks[0]["payload"]["status"] == "failed"
    assert sent_callbacks[0]["payload"]["reason"] == "SUBSCRIBER_BARRED"


def test_mock_callback_outcome_header_sends_failed_callback(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    response = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(),
        headers={"X-Mock-Callback-Outcome": "failed"},
    )
    assert response.status_code == 202
    assert len(sent_callbacks) == 1
    assert sent_callbacks[0]["token"] == "test-topupnet-token"
    assert sent_callbacks[0]["payload"]["status"] == "failed"
    assert sent_callbacks[0]["payload"]["reason"] == "SUBSCRIBER_BARRED"


def test_mock_outcome_refuse_returns_422_without_callbacks(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    response = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(),
        headers={"X-Mock-Outcome": "REFUSE"},
    )
    assert response.status_code == 422
    assert response.json()["status"] == "failed"
    assert response.json()["error_code"] == "INVALID_MSISDN"
    assert sent_callbacks == []


def test_get_topup_status_pending_success_and_unknown(
    client: TestClient, sent_callbacks: list[dict[str, Any]]
) -> None:
    create_topup("PAY-PENDING-001", "01012345678", Decimal("50.00"))

    pending_res = client.get("/topupnet/v1/topups/PAY-PENDING-001")
    assert pending_res.status_code == 200
    assert pending_res.json()["status"] == "pending"

    post_res = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(payment_reference="PAY-DONE-002"),
    )
    assert post_res.status_code == 202
    assert len(sent_callbacks) == 1

    success_res = client.get("/topupnet/v1/topups/PAY-DONE-002")
    assert success_res.status_code == 200
    assert success_res.json()["status"] == "success"

    unknown_res = client.get("/topupnet/v1/topups/PAY-UNKNOWN-999")
    assert unknown_res.status_code == 404
    assert unknown_res.json()["status"] == "not_found"
    assert unknown_res.json()["error_code"] == "PAYMENT_NOT_RECORDED"


@pytest.mark.parametrize("amount", ["1e30", "0.001"])
def test_topup_rejects_unusable_amount(
    client: TestClient, sent_callbacks: list[dict[str, Any]], amount: str
) -> None:
    response = client.post(
        "/topupnet/v1/topups",
        json=valid_topup_body(amount_egp=amount),
    )
    assert response.status_code == 422
    assert response.json()["status"] == "failed"
    assert response.json()["error_code"] == "INVALID_AMOUNT"
    assert sent_callbacks == []


def test_inquiry_rejects_non_ascii_digits(client: TestClient) -> None:
    arabic_digit_phone = "01" + "\u0660" * 9
    response = client.post(
        "/topupnet/v1/inquiries",
        json={"phone_number": arabic_digit_phone},
    )
    assert response.status_code == 404
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "INVALID_MSISDN"
