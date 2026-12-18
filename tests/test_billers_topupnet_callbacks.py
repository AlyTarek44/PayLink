import hmac
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.billers.api import get_callback_handler, router
from app.modules.billers.callbacks import CallbackContext, TopUpNetCallbackHandler
from app.modules.billers.types import BillerResponse, BillerResult

SECRET_TOKEN = "topupnet-secret-token"


@dataclass(frozen=True)
class SavedCallback:
    biller_request_id: int
    result: BillerResult
    raw_payload: dict[str, Any]
    is_duplicate: bool


class InMemoryCallbackRepository:
    def __init__(self) -> None:
        self.requests: dict[str, CallbackContext] = {}
        self.callbacks: list[SavedCallback] = []

    def add_request(
        self,
        payment_reference: str,
        biller_request_id: int = 1,
        amount: Decimal = Decimal("100.00"),
        payment_is_final: bool = False,
    ) -> None:
        self.requests[payment_reference] = CallbackContext(
            biller_request_id=biller_request_id,
            amount=amount,
            payment_is_final=payment_is_final,
        )

    def find_topupnet_request(self, payment_reference: str) -> CallbackContext | None:
        return self.requests.get(payment_reference)

    def has_first_callback(self, biller_request_id: int) -> bool:
        return any(
            cb.biller_request_id == biller_request_id and not cb.is_duplicate
            for cb in self.callbacks
        )

    def save_callback(
        self,
        biller_request_id: int,
        result: BillerResult,
        raw_payload: dict[str, Any],
        is_duplicate: bool,
    ) -> None:
        self.callbacks.append(
            SavedCallback(
                biller_request_id=biller_request_id,
                result=result,
                raw_payload=raw_payload,
                is_duplicate=is_duplicate,
            )
        )


class RecordingApplyStub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, BillerResponse]] = []

    def __call__(self, payment_reference: str, response: BillerResponse) -> None:
        self.calls.append((payment_reference, response))


def success_payload(
    payment_reference: str = "PAY-2026-000003",
    amount_egp: object = "100.00",
    status: str = "success",
) -> dict[str, Any]:
    return {
        "payment_reference": payment_reference,
        "biller_txn_id": "TUN-7749201",
        "status": status,
        "amount_egp": amount_egp,
        "reason": None,
        "processed_at": "2026-12-16T03:00:00Z",
    }


def make_handler(
    amount: str = "100.00",
    payment_is_final: bool = False,
) -> tuple[InMemoryCallbackRepository, RecordingApplyStub, TopUpNetCallbackHandler]:
    repo = InMemoryCallbackRepository()
    repo.add_request(
        payment_reference="PAY-2026-000003",
        biller_request_id=42,
        amount=Decimal(amount),
        payment_is_final=payment_is_final,
    )
    apply = RecordingApplyStub()
    handler = TopUpNetCallbackHandler(
        repository=repo,
        apply_biller_result=apply,
        expected_token=SECRET_TOKEN,
    )
    return repo, apply, handler


@pytest.mark.parametrize("bad_token", [None, "", "wrong-token"])
def test_step1_invalid_token_returns_401_before_payload_checks(
    bad_token: str | None,
) -> None:
    repo, apply, handler = make_handler()
    outcome = handler.handle(bad_token, None)
    assert outcome.http_status == 401
    assert outcome.body["error_code"] == "INVALID_CALLBACK_TOKEN"
    assert repo.callbacks == []
    assert apply.calls == []


@pytest.mark.parametrize(
    "bad_payload",
    [
        None,
        ["not", "an", "object"],
        {"status": "pending", "amount_egp": "100.00"},
        {"payment_reference": "PAY-2026-999999", "amount_egp": "100.00"},
        {"payment_reference": "PAY-2026-999999", "status": "success"},
    ],
)
def test_step2_malformed_payload_returns_400_before_lookup(
    bad_payload: object,
) -> None:
    repo, apply, handler = make_handler()
    outcome = handler.handle(SECRET_TOKEN, bad_payload)
    assert outcome.http_status == 400
    assert outcome.body["error_code"] == "MALFORMED_PAYLOAD"
    assert repo.callbacks == []
    assert apply.calls == []


def test_step3_unknown_payment_reference_returns_404_before_status_check() -> None:
    repo, apply, handler = make_handler()
    outcome = handler.handle(
        SECRET_TOKEN,
        success_payload(payment_reference="PAY-2026-999999", status="invalid"),
    )
    assert outcome.http_status == 404
    assert outcome.body["error_code"] == "UNKNOWN_PAYMENT_REFERENCE"
    assert repo.callbacks == []
    assert apply.calls == []


def test_step4_invalid_status_returns_422_before_amount_check() -> None:
    repo, apply, handler = make_handler()
    outcome = handler.handle(
        SECRET_TOKEN,
        success_payload(status="pending", amount_egp="-10.00"),
    )
    assert outcome.http_status == 422
    assert outcome.body["error_code"] == "INVALID_CALLBACK_STATUS"
    assert repo.callbacks == []
    assert apply.calls == []


@pytest.mark.parametrize("bad_amount", ["not-a-number", "0.00", "-25.00", "NaN"])
def test_step5_invalid_amount_returns_422(bad_amount: str) -> None:
    repo, apply, handler = make_handler(amount="100.00")
    outcome = handler.handle(SECRET_TOKEN, success_payload(amount_egp=bad_amount))
    assert outcome.http_status == 422
    assert outcome.body["error_code"] == "INVALID_CALLBACK_AMOUNT"
    assert repo.callbacks == []
    assert apply.calls == []


def test_step5_amount_mismatch_returns_422() -> None:
    repo, apply, handler = make_handler(amount="100.00")
    outcome = handler.handle(SECRET_TOKEN, success_payload(amount_egp="150.00"))
    assert outcome.http_status == 422
    assert outcome.body["error_code"] == "AMOUNT_MISMATCH"
    assert repo.callbacks == []
    assert apply.calls == []


def test_step7_first_valid_success_callback_completes_once() -> None:
    repo, apply, handler = make_handler(amount="100.00")
    outcome = handler.handle(SECRET_TOKEN, success_payload())
    assert outcome.http_status == 200
    assert outcome.body == {
        "status": "acknowledged",
        "payment_reference": "PAY-2026-000003",
    }
    assert apply.calls == [
        (
            "PAY-2026-000003",
            BillerResponse(
                result=BillerResult.CONFIRMED,
                biller_txn_id="TUN-7749201",
            ),
        )
    ]
    assert len(repo.callbacks) == 1
    assert repo.callbacks[0].result is BillerResult.CONFIRMED
    assert repo.callbacks[0].is_duplicate is False


def test_step7_first_valid_failed_callback_refuses_with_reason() -> None:
    repo, apply, handler = make_handler(amount="100.00")
    failed_payload = {
        "payment_reference": "PAY-2026-000003",
        "biller_txn_id": "TUN-7749202",
        "status": "failed",
        "amount_egp": "100.00",
        "reason": "SUBSCRIBER_BARRED",
        "processed_at": "2026-12-16T03:00:00Z",
    }
    outcome = handler.handle(SECRET_TOKEN, failed_payload)
    assert outcome.http_status == 200
    assert outcome.body == {
        "status": "acknowledged",
        "payment_reference": "PAY-2026-000003",
    }
    assert apply.calls == [
        (
            "PAY-2026-000003",
            BillerResponse(
                result=BillerResult.REFUSED,
                error_code="SUBSCRIBER_BARRED",
                failure_reason="TopUpNet refused top-up: SUBSCRIBER_BARRED",
            ),
        )
    ]
    assert len(repo.callbacks) == 1
    assert repo.callbacks[0].result is BillerResult.REFUSED
    assert repo.callbacks[0].is_duplicate is False


def test_hard_case_6_duplicate_success_callback_is_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    repo, apply, handler = make_handler(amount="100.00")

    first = handler.handle(SECRET_TOKEN, success_payload())
    second = handler.handle(SECRET_TOKEN, success_payload())

    assert first.http_status == 200
    assert first.body == {
        "status": "acknowledged",
        "payment_reference": "PAY-2026-000003",
    }
    assert second.http_status == 200
    assert second.body == {
        "status": "duplicate_ignored",
        "payment_reference": "PAY-2026-000003",
    }
    assert len(apply.calls) == 1
    assert len(repo.callbacks) == 2
    assert repo.callbacks[0].is_duplicate is False
    assert repo.callbacks[1].is_duplicate is True
    assert "PAY-2026-000003" in caplog.text
    assert SECRET_TOKEN not in caplog.text


def test_callback_for_already_final_payment_is_duplicate() -> None:
    repo, apply, handler = make_handler(amount="100.00", payment_is_final=True)
    outcome = handler.handle(SECRET_TOKEN, success_payload())
    assert outcome.http_status == 200
    assert outcome.body == {
        "status": "duplicate_ignored",
        "payment_reference": "PAY-2026-000003",
    }
    assert apply.calls == []
    assert len(repo.callbacks) == 1
    assert repo.callbacks[0].is_duplicate is True


def test_token_comparison_uses_compare_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compared: list[tuple[str, str]] = []
    real_compare_digest = hmac.compare_digest

    def spy_compare_digest(a: str, b: str) -> bool:
        compared.append((a, b))
        return real_compare_digest(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy_compare_digest)
    _, _, handler = make_handler()
    handler.handle("candidate-token", success_payload())
    assert compared == [("candidate-token", SECRET_TOKEN)]


def _build_test_client(handler: TopUpNetCallbackHandler) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_callback_handler] = lambda: handler
    return TestClient(app)


def test_http_callback_invalid_token_returns_401() -> None:
    _, apply, handler = make_handler()
    client = _build_test_client(handler)
    response = client.post(
        "/api/v1/callbacks/topupnet",
        content=b"{not-valid-json",
        headers={
            "X-Biller-Token": "wrong-token",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 401
    assert response.json()["error_code"] == "INVALID_CALLBACK_TOKEN"
    assert apply.calls == []


def test_http_callback_malformed_json_with_valid_token_returns_400() -> None:
    repo, apply, handler = make_handler()
    client = _build_test_client(handler)
    response = client.post(
        "/api/v1/callbacks/topupnet",
        content=b"{not-valid-json",
        headers={
            "X-Biller-Token": SECRET_TOKEN,
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 400
    assert response.json()["error_code"] == "MALFORMED_PAYLOAD"
    assert repo.callbacks == []
    assert apply.calls == []


def test_http_callback_valid_request_returns_200() -> None:
    repo, apply, handler = make_handler()
    client = _build_test_client(handler)
    response = client.post(
        "/api/v1/callbacks/topupnet",
        json=success_payload(),
        headers={"X-Biller-Token": SECRET_TOKEN},
    )
    assert response.status_code == 200
    assert response.json() == {
        "status": "acknowledged",
        "payment_reference": "PAY-2026-000003",
    }
    assert len(apply.calls) == 1
    assert len(repo.callbacks) == 1
