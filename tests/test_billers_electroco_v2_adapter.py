from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.modules.billers.adapters.electroco_v2 import (
    ElectroCoV2Adapter,
    egp_to_piasters,
    piasters_to_egp,
    sign_request,
)
from app.modules.billers.errors import BillerInquiryRejectedError, BillerUnavailableError
from app.modules.billers.types import BillerRequest, BillerResult, BillInquiry
from mock_billers import store
from mock_billers.main import app
from mock_billers.routers import electroco_v2

FIXED_TIME = datetime(2026, 12, 10, 10, 15, 30, tzinfo=UTC)
TEST_SECRET = "test-secret"


@pytest.fixture(autouse=True)
def clean_v2_state(monkeypatch: pytest.MonkeyPatch) -> None:
    store.reset_store()
    electroco_v2.reset_v2_state()
    monkeypatch.setattr(electroco_v2, "DEFAULT_DELAY_MS", 0)
    monkeypatch.setenv("ELECTROCO_V2_SECRET", TEST_SECRET)


def make_mock_adapter(
    handler: Callable[[httpx.Request], httpx.Response],
    timeout_seconds: float = 10.0,
    secret: str = TEST_SECRET,
) -> ElectroCoV2Adapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ElectroCoV2Adapter(
        base_url="http://mock-billers:8001",
        timeout_seconds=timeout_seconds,
        secret=secret,
        client=client,
        clock=lambda: FIXED_TIME,
    )


def make_live_adapter(
    timeout_seconds: float = 10.0,
    secret: str = TEST_SECRET,
) -> ElectroCoV2Adapter:
    return ElectroCoV2Adapter(
        base_url="http://mock-billers:8001",
        timeout_seconds=timeout_seconds,
        secret=secret,
        client=TestClient(app),
        clock=lambda: FIXED_TIME,
    )


def sample_request(
    payment_reference: str = "PAY-2026-000001",
    meter_number: str = "123456789",
    amount: Decimal = Decimal("350.00"),
) -> BillerRequest:
    return BillerRequest(
        payment_reference=payment_reference,
        input_values={"meter_number": meter_number},
        amount=amount,
    )


def test_sign_request_matches_known_vector() -> None:
    signature = sign_request("test-secret", "2026-12-10T10:15:30Z", '{"meter_id":"123456789"}')
    assert signature == "983a1acad82d0b492a9c53768cd785fb5018f05a243800b7a9a53304cd9fed6f"


def test_sign_request_empty_body_matches_known_vector() -> None:
    signature = sign_request("test-secret", "2026-12-10T10:15:30Z", "")
    assert signature == "0438c1d90bfc36c66dbad2311688783306413254bcc3ce390131e90bf788d3d7"


def test_piaster_conversions() -> None:
    assert egp_to_piasters(Decimal("350.00")) == 35000
    assert piasters_to_egp(35000) == Decimal("350.00")
    assert egp_to_piasters(Decimal("0.01")) == 1
    assert piasters_to_egp(1) == Decimal("0.01")


def test_adapter_signs_exact_serialized_json_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/electroco/v2/bills/lookup"
        raw_body = request.content.decode("utf-8")
        assert raw_body == '{"meter_id":"123456789"}'
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["X-Timestamp"] == "2026-12-10T10:15:30Z"
        assert (
            request.headers["X-Signature"]
            == "983a1acad82d0b492a9c53768cd785fb5018f05a243800b7a9a53304cd9fed6f"
        )
        return httpx.Response(
            200,
            json={"outcome": "OK", "meter_id": "123456789", "amount_piasters": 35000},
        )

    adapter = make_mock_adapter(handler)
    amount = adapter.inquire(BillInquiry(input_values={"meter_number": "123456789"}))
    assert amount == Decimal("350.00")


def test_inquire_pay_and_query_status_against_real_mock() -> None:
    adapter = make_live_adapter()

    amount = adapter.inquire(BillInquiry(input_values={"meter_number": "123456789"}))
    assert amount == Decimal("350.00")

    pay_response = adapter.pay(sample_request())
    assert pay_response.result is BillerResult.CONFIRMED
    assert pay_response.biller_txn_id == "ECV2-900142"
    assert pay_response.error_code is None

    status_response = adapter.query_status("PAY-2026-000001")
    assert status_response.result is BillerResult.CONFIRMED
    assert status_response.biller_txn_id == "ECV2-900142"


def test_pay_refusal_against_real_mock() -> None:
    adapter = make_live_adapter()
    response = adapter.pay(sample_request(meter_number="000000422"))
    assert response.result is BillerResult.REFUSED
    assert response.error_code == "BILL_ALREADY_PAID"
    assert response.failure_reason is not None


def test_wrong_secret_on_inquire_raises_rejected_error() -> None:
    adapter = make_live_adapter(secret="wrong-secret")
    with pytest.raises(BillerInquiryRejectedError) as exc_info:
        adapter.inquire(BillInquiry(input_values={"meter_number": "123456789"}))
    assert exc_info.value.error_code == "INVALID_SIGNATURE"


def test_wrong_secret_on_pay_returns_refused() -> None:
    adapter = make_live_adapter(secret="wrong-secret")
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.REFUSED
    assert response.error_code == "INVALID_SIGNATURE"


def test_wrong_secret_on_query_status_returns_no_answer() -> None:
    adapter = make_live_adapter(secret="wrong-secret")
    response = adapter.query_status("PAY-2026-000001")
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "INVALID_SIGNATURE"


def test_pay_timeout_with_short_adapter_timeout_returns_no_answer() -> None:
    seen_timeouts: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(request.extensions.get("timeout"))
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = make_mock_adapter(handler, timeout_seconds=0.05)
    response = adapter.pay(sample_request())

    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "BILLER_TIMEOUT"
    assert response.failure_reason == "Biller did not respond within 0.05 seconds"
    assert isinstance(seen_timeouts[0], dict)
    assert seen_timeouts[0]["read"] == 0.05


def test_pay_connection_error_and_500_return_no_answer() -> None:
    def conn_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    conn_response = make_mock_adapter(conn_error).pay(sample_request())
    assert conn_response.result is BillerResult.NO_ANSWER
    assert conn_response.error_code == "BILLER_UNREACHABLE"

    def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "boom"})

    err_response = make_mock_adapter(server_error).pay(sample_request())
    assert err_response.result is BillerResult.NO_ANSWER
    assert err_response.error_code == "INVALID_RESPONSE"


def test_pay_invalid_json_and_unknown_outcome_return_no_answer() -> None:
    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not-json")

    def unknown_body(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"outcome": "MYSTERY"})

    assert make_mock_adapter(bad_json).pay(sample_request()).error_code == "INVALID_RESPONSE"
    assert make_mock_adapter(unknown_body).pay(sample_request()).error_code == "INVALID_RESPONSE"


def test_query_status_pending_404_and_rejected() -> None:
    def pending_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/electroco/v2/transactions/PAY-2026-000001"
        assert (
            request.headers["X-Signature"]
            == "0438c1d90bfc36c66dbad2311688783306413254bcc3ce390131e90bf788d3d7"
        )
        return httpx.Response(
            200,
            json={"outcome": "PENDING", "external_ref": "PAY-2026-000001"},
        )

    pending = make_mock_adapter(pending_handler).query_status("PAY-2026-000001")
    assert pending.result is BillerResult.NO_ANSWER
    assert pending.error_code == "PAYMENT_PROCESSING"

    not_found = make_live_adapter().query_status("PAY-2026-999999")
    assert not_found.result is BillerResult.NO_ANSWER
    assert not_found.error_code == "PAYMENT_NOT_RECORDED"

    def rejected_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "outcome": "REJECTED",
                "external_ref": "PAY-2026-000001",
                "error_code": "BILL_ALREADY_PAID",
                "message": "Already settled",
            },
        )

    rejected = make_mock_adapter(rejected_handler).query_status("PAY-2026-000001")
    assert rejected.result is BillerResult.REFUSED
    assert rejected.error_code == "BILL_ALREADY_PAID"
    assert rejected.failure_reason == "Already settled"


def test_inquire_unavailable_on_error_and_missing_meter_number() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(BillerUnavailableError):
        make_mock_adapter(timeout_handler).inquire(
            BillInquiry(input_values={"meter_number": "123456789"})
        )

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>oops</html>")

    with pytest.raises(BillerUnavailableError):
        make_mock_adapter(bad_json_handler).inquire(
            BillInquiry(input_values={"meter_number": "123456789"})
        )

    def valid_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"outcome": "OK", "amount_piasters": 35000})

    with pytest.raises(ValueError, match="meter_number"):
        make_mock_adapter(valid_handler).inquire(BillInquiry(input_values={}))


def test_inquire_huge_amount_raises_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"outcome": "OK", "amount_piasters": 10**30})

    with pytest.raises(
        BillerUnavailableError,
        match="ElectroCo returned invalid amount_piasters",
    ):
        make_mock_adapter(handler).inquire(BillInquiry(input_values={"meter_number": "123456789"}))
