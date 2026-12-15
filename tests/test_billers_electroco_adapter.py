import json
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from app.modules.billers.adapters.electroco import ElectroCoAdapter
from app.modules.billers.errors import BillerInquiryRejectedError, BillerUnavailableError
from app.modules.billers.types import BillerRequest, BillerResult, BillInquiry


def make_adapter(
    handler: Callable[[httpx.Request], httpx.Response],
    timeout_seconds: float = 10.0,
) -> ElectroCoAdapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ElectroCoAdapter(
        base_url="http://mock-billers:8001",
        timeout_seconds=timeout_seconds,
        client=client,
    )


def sample_request() -> BillerRequest:
    return BillerRequest(
        payment_reference="PAY-2026-000001",
        input_values={"meter_number": "123456789"},
        amount=Decimal("350.00"),
    )


def test_inquire_success_returns_decimal() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/electroco/v1/inquiries"
        assert json.loads(request.content) == {"meter_number": "123456789"}
        return httpx.Response(
            200,
            json={
                "status": "success",
                "meter_number": "123456789",
                "amount_egp": "350.00",
                "currency": "EGP",
            },
        )

    adapter = make_adapter(handler)
    amount = adapter.inquire(BillInquiry(input_values={"meter_number": "123456789"}))
    assert amount == Decimal("350.00")


def test_inquire_404_raises_rejected_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "status": "error",
                "error_code": "METER_NOT_FOUND",
                "message": "No active electricity account found for meter 999999999",
            },
        )

    adapter = make_adapter(handler)
    with pytest.raises(BillerInquiryRejectedError) as exc_info:
        adapter.inquire(BillInquiry(input_values={"meter_number": "999999999"}))

    assert exc_info.value.error_code == "METER_NOT_FOUND"
    assert "999999999" in exc_info.value.message


def test_inquire_timeout_raises_unavailable_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = make_adapter(handler)
    with pytest.raises(BillerUnavailableError):
        adapter.inquire(BillInquiry(input_values={"meter_number": "123456789"}))


def test_pay_confirmed_sends_decimal_string_and_returns_txn_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/electroco/v1/payments"
        body = json.loads(request.content)
        assert body == {
            "payment_reference": "PAY-2026-000001",
            "meter_number": "123456789",
            "amount_egp": "350.00",
            "currency": "EGP",
        }
        assert isinstance(body["amount_egp"], str)
        return httpx.Response(
            200,
            json={
                "status": "confirmed",
                "payment_reference": "PAY-2026-000001",
                "biller_txn_id": "EC-20261215-00001",
                "meter_number": "123456789",
                "amount_egp": "350.00",
                "currency": "EGP",
                "confirmed_at": "2026-12-15T12:00:00Z",
            },
        )

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.CONFIRMED
    assert response.biller_txn_id == "EC-20261215-00001"
    assert response.error_code is None


def test_pay_refused_returns_refused_with_biller_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "status": "refused",
                "payment_reference": "PAY-2026-000001",
                "error_code": "BILL_ALREADY_PAID",
                "message": "Invoice for meter 123456789 has already been settled",
            },
        )

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.REFUSED
    assert response.error_code == "BILL_ALREADY_PAID"
    assert response.failure_reason == "Invoice for meter 123456789 has already been settled"


def test_pay_timeout_returns_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = make_adapter(handler, timeout_seconds=10.0)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "BILLER_TIMEOUT"
    assert response.failure_reason == "Biller did not respond within 10 seconds"


def test_pay_connection_error_returns_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "BILLER_UNREACHABLE"


def test_pay_500_returns_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "internal error"})

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "INVALID_RESPONSE"


def test_query_status_confirmed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/electroco/v1/payments/PAY-2026-000001"
        return httpx.Response(
            200,
            json={
                "status": "confirmed",
                "payment_reference": "PAY-2026-000001",
                "biller_txn_id": "EC-20261215-00001",
            },
        )

    adapter = make_adapter(handler)
    response = adapter.query_status("PAY-2026-000001")
    assert response.result is BillerResult.CONFIRMED
    assert response.biller_txn_id == "EC-20261215-00001"


def test_query_status_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "refused",
                "payment_reference": "PAY-2026-000001",
                "error_code": "BILL_ALREADY_PAID",
                "message": "Payment was rejected by ElectroCo billing engine",
            },
        )

    adapter = make_adapter(handler)
    response = adapter.query_status("PAY-2026-000001")
    assert response.result is BillerResult.REFUSED
    assert response.error_code == "BILL_ALREADY_PAID"
    assert response.failure_reason == "Payment was rejected by ElectroCo billing engine"


def test_query_status_processing_returns_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "processing",
                "payment_reference": "PAY-2026-000001",
            },
        )

    adapter = make_adapter(handler)
    response = adapter.query_status("PAY-2026-000001")
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "PAYMENT_PROCESSING"


def test_query_status_404_returns_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "status": "not_found",
                "payment_reference": "PAY-2026-999999",
                "error_code": "PAYMENT_NOT_RECORDED",
                "message": "No payment recorded for reference PAY-2026-999999",
            },
        )

    adapter = make_adapter(handler)
    response = adapter.query_status("PAY-2026-999999")
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "PAYMENT_NOT_RECORDED"
