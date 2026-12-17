import json
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from app.modules.billers.adapters.topupnet import TopUpNetAdapter
from app.modules.billers.errors import (
    BillerInquiryRejectedError,
    BillerUnavailableError,
)
from app.modules.billers.types import (
    BillerRequest,
    BillerResponse,
    BillerResult,
    BillInquiry,
)

BASE_URL = "http://mock-billers:8001"
CALLBACK_URL = "http://api:8000/api/v1/callbacks/topupnet"


def build_adapter(
    handler: Callable[[httpx.Request], httpx.Response],
    timeout_seconds: float = 10.0,
) -> TopUpNetAdapter:
    client = httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url=BASE_URL,
        timeout=timeout_seconds,
    )
    return TopUpNetAdapter(
        base_url=BASE_URL,
        callback_url=CALLBACK_URL,
        timeout_seconds=timeout_seconds,
        client=client,
    )


def sample_request() -> BillerRequest:
    return BillerRequest(
        payment_reference="PAY-2026-000003",
        input_values={"phone_number": "01012345678"},
        amount=Decimal("100"),
    )


def test_pay_202_returns_accepted_and_formats_decimal_amount() -> None:
    captured_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            202,
            json={
                "status": "accepted",
                "payment_reference": "PAY-2026-000003",
                "biller_txn_id": "TUN-7749201",
                "message": "Top-up queued for asynchronous execution",
            },
        )

    adapter = build_adapter(handler)
    response = adapter.pay(sample_request())

    assert captured_body == {
        "payment_reference": "PAY-2026-000003",
        "phone_number": "01012345678",
        "amount_egp": "100.00",
        "currency": "EGP",
        "callback_url": CALLBACK_URL,
    }
    assert response == BillerResponse(
        result=BillerResult.ACCEPTED,
        biller_txn_id="TUN-7749201",
    )


def test_pay_422_returns_refused_with_message() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "status": "failed",
                "payment_reference": "PAY-2026-000003",
                "error_code": "INVALID_MSISDN",
                "message": "Subscriber phone number is not registered on TopUpNet",
            },
        )

    adapter = build_adapter(handler)
    response = adapter.pay(sample_request())

    assert response == BillerResponse(
        result=BillerResult.REFUSED,
        error_code="INVALID_MSISDN",
        failure_reason="Subscriber phone number is not registered on TopUpNet",
    )


def test_pay_timeout_returns_no_answer_biller_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = build_adapter(handler, timeout_seconds=10.0)
    response = adapter.pay(sample_request())

    assert response == BillerResponse(
        result=BillerResult.NO_ANSWER,
        error_code="BILLER_TIMEOUT",
        failure_reason="Biller did not respond within 10 seconds",
    )


def test_pay_connection_error_returns_no_answer_biller_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    adapter = build_adapter(handler)
    response = adapter.pay(sample_request())

    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "BILLER_UNREACHABLE"


def test_pay_5xx_returns_no_answer_invalid_response() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"status": "error"})

    adapter = build_adapter(handler)
    response = adapter.pay(sample_request())

    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "INVALID_RESPONSE"


@pytest.mark.parametrize(
    ("http_status", "body", "expected_result", "expected_txn_id"),
    [
        (
            200,
            {"status": "success", "biller_txn_id": "TUN-7749201"},
            BillerResult.CONFIRMED,
            "TUN-7749201",
        ),
        (
            200,
            {"status": "failed", "reason": "SUBSCRIBER_BARRED"},
            BillerResult.REFUSED,
            None,
        ),
        (
            200,
            {"status": "pending"},
            BillerResult.NO_ANSWER,
            None,
        ),
        (
            404,
            {"status": "not_found", "error_code": "PAYMENT_NOT_RECORDED"},
            BillerResult.NO_ANSWER,
            None,
        ),
    ],
)
def test_query_status_maps_each_status(
    http_status: int,
    body: dict[str, object],
    expected_result: BillerResult,
    expected_txn_id: str | None,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(http_status, json=body)

    adapter = build_adapter(handler)
    response = adapter.query_status("PAY-2026-000003")

    assert response.result is expected_result
    assert response.biller_txn_id == expected_txn_id


def test_inquire_active_subscriber_returns_amount_due() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "active",
                "phone_number": "01012345678",
                "operator": "TopUpNet-EG",
                "currency": "EGP",
            },
        )

    adapter = build_adapter(handler)
    inquiry = BillInquiry(
        input_values={"phone_number": "01012345678"},
        amount_due=Decimal("50.00"),
    )

    assert adapter.inquire(inquiry) == Decimal("50.00")


def test_inquire_invalid_phone_raises_rejection_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "status": "error",
                "error_code": "INVALID_MSISDN",
                "message": "Subscriber phone number is not registered on TopUpNet",
            },
        )

    adapter = build_adapter(handler)
    inquiry = BillInquiry(input_values={"phone_number": "02012345678"})

    with pytest.raises(BillerInquiryRejectedError) as exc_info:
        adapter.inquire(inquiry)

    assert exc_info.value.error_code == "INVALID_MSISDN"


def test_inquire_5xx_raises_unavailable_error() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"status": "error"})

    adapter = build_adapter(handler)
    inquiry = BillInquiry(input_values={"phone_number": "01012345678"})

    with pytest.raises(BillerUnavailableError):
        adapter.inquire(inquiry)
