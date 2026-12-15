import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape

import httpx

from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.errors import BillerInquiryRejectedError, BillerUnavailableError
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQ_NS = "http://aquaco.eg/billing"
XML_CONTENT_TYPE = "text/xml; charset=utf-8"

_UNSAFE_XML_PATTERN = re.compile(r"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)

_REFUSED_MESSAGES: dict[str, str] = {
    "AQ_ERR_OVERPAY": "AquaCo refused payment: amount exceeds bill balance",
    "AQ_ERR_ACCOUNT_NOT_FOUND": "AquaCo refused payment: invalid customer account number",
    "AQ_ERR_ACCOUNT_SUSPENDED": "AquaCo refused payment: customer account is suspended",
}


class _InvalidSoapResponseError(Exception):
    """Raised internally when a SOAP XML response is unsafe, malformed, or incomplete."""


def _extract_customer_number(input_values: dict[str, str]) -> str:
    customer_number = input_values.get("customer_number")
    if not customer_number or not customer_number.strip():
        raise ValueError("Missing required input field: customer_number")
    return customer_number.strip()


def _format_timeout_seconds(seconds: float) -> str:
    if seconds.is_integer():
        return str(int(seconds))
    return f"{seconds:g}"


def _soap_envelope(inner_xml: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<soap:Envelope xmlns:soap="{SOAP_NS}" xmlns:aq="{AQ_NS}">\n'
        "  <soap:Body>\n"
        f"{inner_xml}\n"
        "  </soap:Body>\n"
        "</soap:Envelope>"
    )


def _child_text(parent: ET.Element, tag_name: str) -> str | None:
    child = parent.find(f"{{{AQ_NS}}}{tag_name}")
    if child is None or child.text is None:
        return None
    value = child.text.strip()
    return value if value else None


def _parse_soap_operation(xml_text: str, expected_tag: str) -> ET.Element:
    if _UNSAFE_XML_PATTERN.search(xml_text):
        raise _InvalidSoapResponseError(
            "AquaCo returned unsafe XML containing DOCTYPE or ENTITY declaration"
        )
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise _InvalidSoapResponseError("AquaCo returned malformed SOAP XML") from exc

    if root.tag != f"{{{SOAP_NS}}}Envelope":
        raise _InvalidSoapResponseError("AquaCo XML root is not soap:Envelope")

    body = root.find(f"{{{SOAP_NS}}}Body")
    if body is None or len(body) != 1:
        raise _InvalidSoapResponseError("AquaCo XML soap:Body is missing or invalid")

    operation = body[0]
    if operation.tag != f"{{{AQ_NS}}}{expected_tag}":
        raise _InvalidSoapResponseError(f"Expected aq:{expected_tag} in AquaCo response")

    return operation


def _map_payment_result(
    result_code: str,
    receipt_no: str | None,
    failure_detail: str | None,
) -> BillerResponse:
    if result_code == "00":
        return BillerResponse(
            result=BillerResult.CONFIRMED,
            biller_txn_id=receipt_no,
        )

    if result_code in _REFUSED_MESSAGES:
        return BillerResponse(
            result=BillerResult.REFUSED,
            error_code=result_code,
            failure_reason=_REFUSED_MESSAGES[result_code],
        )

    return BillerResponse(
        result=BillerResult.NO_ANSWER,
        error_code=result_code,
        failure_reason=failure_detail or f"AquaCo returned non-final result code: {result_code}",
    )


class AquaCoAdapter(BillerAdapter):
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._client = (
            client
            if client is not None
            else httpx.Client(base_url=self._base_url, timeout=self._timeout_seconds)
        )

    def _timeout_message(self) -> str:
        seconds_label = _format_timeout_seconds(self._timeout_seconds)
        return f"Biller did not respond within {seconds_label} seconds"

    def _post_soap(self, soap_action: str, xml_body: str) -> httpx.Response:
        url = f"{self._base_url}/aquaco/soap"
        headers = {
            "Content-Type": XML_CONTENT_TYPE,
            "SOAPAction": f'"{soap_action}"',
        }
        return self._client.post(
            url,
            content=xml_body.encode("utf-8"),
            headers=headers,
            timeout=self._timeout_seconds,
        )

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        account_ref = _extract_customer_number(inquiry.input_values)
        xml_body = _soap_envelope(
            "    <aq:InquireWaterBillRequest>\n"
            f"      <aq:AccountRef>{escape(account_ref)}</aq:AccountRef>\n"
            "    </aq:InquireWaterBillRequest>"
        )
        try:
            response = self._post_soap("InquireWaterBill", xml_body)
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise BillerUnavailableError("AquaCo inquiry service is unavailable") from exc

        if response.status_code >= 500:
            raise BillerUnavailableError(f"AquaCo returned HTTP {response.status_code}")

        if response.status_code != 200:
            raise BillerUnavailableError(f"AquaCo returned HTTP {response.status_code}")

        try:
            operation = _parse_soap_operation(response.text, "InquireWaterBillResponse")
        except _InvalidSoapResponseError as exc:
            raise BillerUnavailableError(str(exc)) from exc

        result_code = _child_text(operation, "ResultCode")
        if result_code is None:
            raise BillerUnavailableError("AquaCo inquiry response missing ResultCode")

        if result_code == "00":
            raw_balance = _child_text(operation, "OutstandingBalance")
            if raw_balance is None:
                raise BillerUnavailableError("AquaCo inquiry response missing OutstandingBalance")
            try:
                return Decimal(raw_balance).quantize(Decimal("0.01"))
            except InvalidOperation as exc:
                raise BillerUnavailableError("AquaCo returned invalid OutstandingBalance") from exc

        detail = (
            _child_text(operation, "FailureDetail")
            or _REFUSED_MESSAGES.get(result_code)
            or f"AquaCo inquiry rejected with code {result_code}"
        )
        raise BillerInquiryRejectedError(error_code=result_code, message=detail)

    def pay(self, request: BillerRequest) -> BillerResponse:
        account_ref = _extract_customer_number(request.input_values)
        amount_str = f"{request.amount.quantize(Decimal('0.01')):.2f}"
        xml_body = _soap_envelope(
            "    <aq:PayWaterBillRequest>\n"
            f"      <aq:ExternalRef>{escape(request.payment_reference)}</aq:ExternalRef>\n"
            f"      <aq:AccountRef>{escape(account_ref)}</aq:AccountRef>\n"
            f"      <aq:PaidAmount>{amount_str}</aq:PaidAmount>\n"
            "      <aq:CurrencyCode>EGP</aq:CurrencyCode>\n"
            "    </aq:PayWaterBillRequest>"
        )
        try:
            response = self._post_soap("PayWaterBill", xml_body)
        except httpx.TimeoutException:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="BILLER_TIMEOUT",
                failure_reason=self._timeout_message(),
            )
        except httpx.RequestError:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="BILLER_UNREACHABLE",
                failure_reason="Could not connect to AquaCo",
            )

        if response.status_code != 200:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason=f"AquaCo returned HTTP {response.status_code}",
            )

        try:
            operation = _parse_soap_operation(response.text, "PayWaterBillResponse")
        except _InvalidSoapResponseError as exc:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason=str(exc),
            )

        result_code = _child_text(operation, "ResultCode")
        if result_code is None:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="AquaCo payment response missing ResultCode",
            )

        return _map_payment_result(
            result_code=result_code,
            receipt_no=_child_text(operation, "AquaReceiptNo"),
            failure_detail=_child_text(operation, "FailureDetail"),
        )

    def query_status(self, reference: str) -> BillerResponse:
        xml_body = _soap_envelope(
            "    <aq:QueryWaterPaymentRequest>\n"
            f"      <aq:ExternalRef>{escape(reference)}</aq:ExternalRef>\n"
            "    </aq:QueryWaterPaymentRequest>"
        )
        try:
            response = self._post_soap("QueryWaterPayment", xml_body)
        except httpx.TimeoutException:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="BILLER_TIMEOUT",
                failure_reason=self._timeout_message(),
            )
        except httpx.RequestError:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="BILLER_UNREACHABLE",
                failure_reason="Could not connect to AquaCo",
            )

        if response.status_code == 404:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="AQ_ERR_NOT_FOUND",
                failure_reason=f"No payment recorded for reference {reference}",
            )

        if response.status_code != 200:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason=f"AquaCo returned HTTP {response.status_code}",
            )

        try:
            operation = _parse_soap_operation(response.text, "PayWaterBillResponse")
        except _InvalidSoapResponseError as exc:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason=str(exc),
            )

        result_code = _child_text(operation, "ResultCode")
        if result_code is None:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="AquaCo status response missing ResultCode",
            )

        return _map_payment_result(
            result_code=result_code,
            receipt_no=_child_text(operation, "AquaReceiptNo"),
            failure_detail=_child_text(operation, "FailureDetail"),
        )
