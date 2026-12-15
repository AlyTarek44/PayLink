import xml.etree.ElementTree as ET
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from app.modules.billers.adapters.aquaco import AquaCoAdapter
from app.modules.billers.errors import BillerInquiryRejectedError, BillerUnavailableError
from app.modules.billers.types import BillerRequest, BillerResult, BillInquiry

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQ_NS = "http://aquaco.eg/billing"


def make_adapter(
    handler: Callable[[httpx.Request], httpx.Response],
    timeout_seconds: float = 10.0,
) -> AquaCoAdapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return AquaCoAdapter(
        base_url="http://mock-billers:8001",
        timeout_seconds=timeout_seconds,
        client=client,
    )


def sample_request() -> BillerRequest:
    return BillerRequest(
        payment_reference="PAY-2026-000010",
        input_values={"customer_number": "WTR-440192"},
        amount=Decimal("200.00"),
    )


def _soap_reply(inner_xml: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<soap:Envelope xmlns:soap="{SOAP_NS}" xmlns:aq="{AQ_NS}">'
        f"<soap:Body>{inner_xml}</soap:Body>"
        "</soap:Envelope>"
    )


def test_inquire_success_returns_decimal() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/aquaco/soap"
        assert request.headers["SOAPAction"] == '"InquireWaterBill"'
        return httpx.Response(
            200,
            text=_soap_reply(
                "<aq:InquireWaterBillResponse>"
                "<aq:ResultCode>00</aq:ResultCode>"
                "<aq:AccountRef>WTR-440192</aq:AccountRef>"
                "<aq:OutstandingBalance>200.00</aq:OutstandingBalance>"
                "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
                "</aq:InquireWaterBillResponse>"
            ),
        )

    adapter = make_adapter(handler)
    balance = adapter.inquire(BillInquiry(input_values={"customer_number": "WTR-440192"}))
    assert balance == Decimal("200.00")


def test_inquire_non_zero_code_raises_rejected_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=_soap_reply(
                "<aq:InquireWaterBillResponse>"
                "<aq:ResultCode>AQ_ERR_ACCOUNT_NOT_FOUND</aq:ResultCode>"
                "<aq:AccountRef>WTR-000000</aq:AccountRef>"
                "</aq:InquireWaterBillResponse>"
            ),
        )

    adapter = make_adapter(handler)
    with pytest.raises(BillerInquiryRejectedError) as exc_info:
        adapter.inquire(BillInquiry(input_values={"customer_number": "WTR-000000"}))

    assert exc_info.value.error_code == "AQ_ERR_ACCOUNT_NOT_FOUND"


def test_inquire_timeout_raises_unavailable_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter = make_adapter(handler)
    with pytest.raises(BillerUnavailableError):
        adapter.inquire(BillInquiry(input_values={"customer_number": "WTR-440192"}))


@pytest.mark.parametrize(
    ("code", "expected_result", "expected_reason"),
    [
        ("00", BillerResult.CONFIRMED, None),
        (
            "AQ_ERR_OVERPAY",
            BillerResult.REFUSED,
            "AquaCo refused payment: amount exceeds bill balance",
        ),
        (
            "AQ_ERR_ACCOUNT_NOT_FOUND",
            BillerResult.REFUSED,
            "AquaCo refused payment: invalid customer account number",
        ),
        (
            "AQ_ERR_ACCOUNT_SUSPENDED",
            BillerResult.REFUSED,
            "AquaCo refused payment: customer account is suspended",
        ),
        ("AQ_ERR_PENDING", BillerResult.NO_ANSWER, None),
        ("AQ_ERR_NOT_FOUND", BillerResult.NO_ANSWER, None),
        ("AQ_ERR_SYS_BUSY", BillerResult.NO_ANSWER, None),
        ("AQ_ERR_UNKNOWN_XYZ", BillerResult.NO_ANSWER, None),
    ],
)
def test_pay_maps_every_result_code(
    code: str,
    expected_result: BillerResult,
    expected_reason: str | None,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        receipt_xml = "<aq:AquaReceiptNo>AQ-991044</aq:AquaReceiptNo>" if code == "00" else ""
        return httpx.Response(
            200,
            text=_soap_reply(
                "<aq:PayWaterBillResponse>"
                f"<aq:ResultCode>{code}</aq:ResultCode>"
                "<aq:ExternalRef>PAY-2026-000010</aq:ExternalRef>"
                f"{receipt_xml}"
                "</aq:PayWaterBillResponse>"
            ),
        )

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is expected_result
    if code == "00":
        assert response.biller_txn_id == "AQ-991044"
        assert response.error_code is None
    else:
        assert response.error_code == code
    if expected_reason is not None:
        assert response.failure_reason == expected_reason


def test_query_status_maps_result_codes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["SOAPAction"] == '"QueryWaterPayment"'
        return httpx.Response(
            200,
            text=_soap_reply(
                "<aq:PayWaterBillResponse>"
                "<aq:ResultCode>AQ_ERR_NOT_FOUND</aq:ResultCode>"
                "<aq:ExternalRef>PAY-2026-999999</aq:ExternalRef>"
                "</aq:PayWaterBillResponse>"
            ),
        )

    adapter = make_adapter(handler)
    response = adapter.query_status("PAY-2026-999999")
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "AQ_ERR_NOT_FOUND"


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


def test_pay_5xx_returns_no_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "INVALID_RESPONSE"


def test_pay_doctype_in_reply_returns_invalid_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        malicious_xml = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE soap:Envelope [<!ENTITY xxe "evil">]>'
            + _soap_reply(
                "<aq:PayWaterBillResponse>"
                "<aq:ResultCode>00</aq:ResultCode>"
                "<aq:ExternalRef>PAY-2026-000010</aq:ExternalRef>"
                "<aq:AquaReceiptNo>AQ-991044</aq:AquaReceiptNo>"
                "</aq:PayWaterBillResponse>"
            )
        )
        return httpx.Response(200, text=malicious_xml)

    adapter = make_adapter(handler)
    response = adapter.pay(sample_request())
    assert response.result is BillerResult.NO_ANSWER
    assert response.error_code == "INVALID_RESPONSE"


def test_pay_builds_well_formed_xml_and_escapes_special_chars() -> None:
    captured_body = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = request.content.decode("utf-8")
        assert request.headers["Content-Type"] == "text/xml; charset=utf-8"
        assert request.headers["SOAPAction"] == '"PayWaterBill"'
        return httpx.Response(
            200,
            text=_soap_reply(
                "<aq:PayWaterBillResponse>"
                "<aq:ResultCode>00</aq:ResultCode>"
                "<aq:ExternalRef>PAY&amp;1&lt;2</aq:ExternalRef>"
                "<aq:AquaReceiptNo>AQ-991044</aq:AquaReceiptNo>"
                "</aq:PayWaterBillResponse>"
            ),
        )

    adapter = make_adapter(handler)
    req = BillerRequest(
        payment_reference="PAY&1<2",
        input_values={"customer_number": "WTR&440<192"},
        amount=Decimal("125.50"),
    )
    response = adapter.pay(req)
    assert response.result is BillerResult.CONFIRMED
    assert "&amp;" in captured_body
    assert "&lt;" in captured_body

    root = ET.fromstring(captured_body)
    body = root.find(f"{{{SOAP_NS}}}Body")
    assert body is not None
    pay_elem = body.find(f"{{{AQ_NS}}}PayWaterBillRequest")
    assert pay_elem is not None
    assert pay_elem.findtext(f"{{{AQ_NS}}}ExternalRef") == "PAY&1<2"
    assert pay_elem.findtext(f"{{{AQ_NS}}}AccountRef") == "WTR&440<192"
    assert pay_elem.findtext(f"{{{AQ_NS}}}PaidAmount") == "125.50"
    assert pay_elem.findtext(f"{{{AQ_NS}}}CurrencyCode") == "EGP"
