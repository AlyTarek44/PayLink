import asyncio
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape

from fastapi import APIRouter, Header, Request
from fastapi.responses import Response

from mock_billers.aquaco_store import (
    AquaCoPayment,
    get_payment,
    next_receipt_no,
    save_payment,
)

DEFAULT_DELAY_MS = 2500
DEFAULT_BALANCE = Decimal("200.00")
FAIL_ACCOUNT_REF = "AQ-FAIL-001"

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQ_NS = "http://aquaco.eg/billing"
XML_MEDIA_TYPE = "text/xml; charset=utf-8"

_UNSAFE_XML_PATTERN = re.compile(r"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)

_FAILURE_DETAILS: dict[str, str] = {
    "AQ_ERR_OVERPAY": "AquaCo refused payment: amount exceeds bill balance",
    "AQ_ERR_ACCOUNT_NOT_FOUND": "AquaCo refused payment: invalid customer account number",
    "AQ_ERR_ACCOUNT_SUSPENDED": "AquaCo refused payment: customer account is suspended",
}

router = APIRouter(prefix="/aquaco", tags=["aquaco"])


def _soap_fault(fault_string: str, status_code: int = 400) -> Response:
    xml_body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<soap:Envelope xmlns:soap="{SOAP_NS}">\n'
        "  <soap:Body>\n"
        "    <soap:Fault>\n"
        "      <faultcode>soap:Client</faultcode>\n"
        f"      <faultstring>{escape(fault_string)}</faultstring>\n"
        "    </soap:Fault>\n"
        "  </soap:Body>\n"
        "</soap:Envelope>"
    )
    return Response(content=xml_body, status_code=status_code, media_type=XML_MEDIA_TYPE)


def _soap_response(inner_xml: str) -> Response:
    xml_body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<soap:Envelope xmlns:soap="{SOAP_NS}" xmlns:aq="{AQ_NS}">\n'
        "  <soap:Body>\n"
        f"{inner_xml}\n"
        "  </soap:Body>\n"
        "</soap:Envelope>"
    )
    return Response(content=xml_body, status_code=200, media_type=XML_MEDIA_TYPE)


def _child_text(parent: ET.Element, tag_name: str) -> str | None:
    child = parent.find(f"{{{AQ_NS}}}{tag_name}")
    if child is None or child.text is None:
        return None
    value = child.text.strip()
    return value if value else None


def _render_payment_response(payment: AquaCoPayment) -> Response:
    if payment.result_code == "00":
        inner = (
            "    <aq:PayWaterBillResponse>\n"
            "      <aq:ResultCode>00</aq:ResultCode>\n"
            f"      <aq:ExternalRef>{escape(payment.external_ref)}</aq:ExternalRef>\n"
            f"      <aq:AquaReceiptNo>{escape(payment.receipt_no or '')}</aq:AquaReceiptNo>\n"
            f"      <aq:StatusText>{escape(payment.status_text or 'SETTLED')}</aq:StatusText>\n"
            "    </aq:PayWaterBillResponse>"
        )
        return _soap_response(inner)

    detail = payment.failure_detail or _FAILURE_DETAILS.get(
        payment.result_code,
        f"Payment rejected with code {payment.result_code}",
    )
    inner = (
        "    <aq:PayWaterBillResponse>\n"
        f"      <aq:ResultCode>{escape(payment.result_code)}</aq:ResultCode>\n"
        f"      <aq:ExternalRef>{escape(payment.external_ref)}</aq:ExternalRef>\n"
        f"      <aq:FailureDetail>{escape(detail)}</aq:FailureDetail>\n"
        "    </aq:PayWaterBillResponse>"
    )
    return _soap_response(inner)


@router.post("/soap")
async def handle_soap_request(
    request: Request,
    soap_action: str | None = Header(default=None, alias="SOAPAction"),
    x_mock_delay_ms: str | None = Header(default=None),
    x_mock_outcome: str | None = Header(default=None),
    x_mock_error_code: str | None = Header(default=None),
) -> Response:
    raw_bytes = await request.body()
    try:
        xml_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return _soap_fault("Request body must be valid UTF-8 XML")

    if _UNSAFE_XML_PATTERN.search(xml_text):
        return _soap_fault("DOCTYPE and ENTITY declarations are not allowed")

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return _soap_fault("Malformed XML in SOAP request")

    if root.tag != f"{{{SOAP_NS}}}Envelope":
        return _soap_fault("Root element must be soap:Envelope")

    body = root.find(f"{{{SOAP_NS}}}Body")
    if body is None or len(body) != 1:
        return _soap_fault("soap:Body must contain exactly one operation element")

    operation_elem = body[0]
    action = (soap_action or "").strip().strip('"')
    if action not in {"InquireWaterBill", "PayWaterBill", "QueryWaterPayment"}:
        return _soap_fault(f"Unknown SOAPAction: {action or 'missing'}")

    delay_ms = DEFAULT_DELAY_MS
    if x_mock_delay_ms is not None:
        try:
            delay_ms = max(0, int(x_mock_delay_ms))
        except ValueError:
            return _soap_fault("X-Mock-Delay-Ms must be an integer")

    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000)

    if action == "InquireWaterBill":
        if operation_elem.tag != f"{{{AQ_NS}}}InquireWaterBillRequest":
            return _soap_fault("Expected aq:InquireWaterBillRequest element")
        account_ref = _child_text(operation_elem, "AccountRef")
        if account_ref is None:
            return _soap_fault("Missing required element: aq:AccountRef")

        is_forced_refuse = x_mock_outcome is not None and x_mock_outcome.strip().upper() == "REFUSE"
        if is_forced_refuse or account_ref == FAIL_ACCOUNT_REF:
            error_code = (x_mock_error_code or "").strip() or "AQ_ERR_ACCOUNT_NOT_FOUND"
            detail = _FAILURE_DETAILS.get(
                error_code,
                f"Inquiry rejected for account {account_ref}",
            )
            inner = (
                "    <aq:InquireWaterBillResponse>\n"
                f"      <aq:ResultCode>{escape(error_code)}</aq:ResultCode>\n"
                f"      <aq:AccountRef>{escape(account_ref)}</aq:AccountRef>\n"
                f"      <aq:FailureDetail>{escape(detail)}</aq:FailureDetail>\n"
                "    </aq:InquireWaterBillResponse>"
            )
            return _soap_response(inner)

        inner = (
            "    <aq:InquireWaterBillResponse>\n"
            "      <aq:ResultCode>00</aq:ResultCode>\n"
            f"      <aq:AccountRef>{escape(account_ref)}</aq:AccountRef>\n"
            f"      <aq:OutstandingBalance>{DEFAULT_BALANCE:.2f}</aq:OutstandingBalance>\n"
            "      <aq:CurrencyCode>EGP</aq:CurrencyCode>\n"
            "    </aq:InquireWaterBillResponse>"
        )
        return _soap_response(inner)

    if action == "PayWaterBill":
        if operation_elem.tag != f"{{{AQ_NS}}}PayWaterBillRequest":
            return _soap_fault("Expected aq:PayWaterBillRequest element")
        external_ref = _child_text(operation_elem, "ExternalRef")
        account_ref = _child_text(operation_elem, "AccountRef")
        raw_amount = _child_text(operation_elem, "PaidAmount")
        currency_code = _child_text(operation_elem, "CurrencyCode")
        if not all([external_ref, account_ref, raw_amount, currency_code]):
            return _soap_fault("Missing required element in aq:PayWaterBillRequest")
        assert external_ref is not None
        assert account_ref is not None
        assert raw_amount is not None
        assert currency_code is not None

        try:
            paid_amount = Decimal(raw_amount).quantize(Decimal("0.01"))
        except InvalidOperation:
            return _soap_fault("PaidAmount must be a valid decimal number")

        existing = get_payment(external_ref)
        if existing is not None:
            return _render_payment_response(existing)

        is_forced_refuse = x_mock_outcome is not None and x_mock_outcome.strip().upper() == "REFUSE"
        if is_forced_refuse:
            error_code = (x_mock_error_code or "").strip() or "AQ_ERR_OVERPAY"
            detail = _FAILURE_DETAILS.get(
                error_code,
                f"Payment refused with code {error_code}",
            )
            payment = save_payment(
                AquaCoPayment(
                    external_ref=external_ref,
                    account_ref=account_ref,
                    paid_amount=paid_amount,
                    currency_code=currency_code,
                    result_code=error_code,
                    failure_detail=detail,
                )
            )
            return _render_payment_response(payment)

        if paid_amount > DEFAULT_BALANCE or account_ref == FAIL_ACCOUNT_REF:
            detail = (
                f"Paid amount {paid_amount:.2f} EGP exceeds open bill balance "
                f"{DEFAULT_BALANCE:.2f} EGP"
                if paid_amount > DEFAULT_BALANCE
                else _FAILURE_DETAILS["AQ_ERR_OVERPAY"]
            )
            payment = save_payment(
                AquaCoPayment(
                    external_ref=external_ref,
                    account_ref=account_ref,
                    paid_amount=paid_amount,
                    currency_code=currency_code,
                    result_code="AQ_ERR_OVERPAY",
                    failure_detail=detail,
                )
            )
            return _render_payment_response(payment)

        payment = save_payment(
            AquaCoPayment(
                external_ref=external_ref,
                account_ref=account_ref,
                paid_amount=paid_amount,
                currency_code=currency_code,
                result_code="00",
                receipt_no=next_receipt_no(),
                status_text="SETTLED",
            )
        )
        return _render_payment_response(payment)

    if operation_elem.tag != f"{{{AQ_NS}}}QueryWaterPaymentRequest":
        return _soap_fault("Expected aq:QueryWaterPaymentRequest element")
    external_ref = _child_text(operation_elem, "ExternalRef")
    if external_ref is None:
        return _soap_fault("Missing required element: aq:ExternalRef")

    existing = get_payment(external_ref)
    if existing is not None:
        return _render_payment_response(existing)

    inner = (
        "    <aq:PayWaterBillResponse>\n"
        "      <aq:ResultCode>AQ_ERR_NOT_FOUND</aq:ResultCode>\n"
        f"      <aq:ExternalRef>{escape(external_ref)}</aq:ExternalRef>\n"
        f"      <aq:FailureDetail>No payment recorded for reference {escape(external_ref)}"
        "</aq:FailureDetail>\n"
        "    </aq:PayWaterBillResponse>"
    )
    return _soap_response(inner)
