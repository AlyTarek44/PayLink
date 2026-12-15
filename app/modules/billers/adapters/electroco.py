from decimal import Decimal, InvalidOperation

import httpx

from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.errors import BillerInquiryRejectedError, BillerUnavailableError
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry


def _extract_meter_number(input_values: dict[str, str]) -> str:
    meter_number = input_values.get("meter_number")
    if not meter_number or not meter_number.strip():
        raise ValueError("Missing required input field: meter_number")
    return meter_number.strip()


def _format_timeout_seconds(seconds: float) -> str:
    if seconds.is_integer():
        return str(int(seconds))
    return f"{seconds:g}"


def _parse_json_dict(response: httpx.Response) -> dict[str, object] | None:
    try:
        data = response.json()
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return data


class ElectroCoAdapter(BillerAdapter):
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

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        meter_number = _extract_meter_number(inquiry.input_values)
        url = f"{self._base_url}/electroco/v1/inquiries"
        try:
            response = self._client.post(
                url,
                json={"meter_number": meter_number},
                timeout=self._timeout_seconds,
            )
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise BillerUnavailableError("ElectroCo inquiry service is unavailable") from exc

        if response.status_code >= 500:
            raise BillerUnavailableError(f"ElectroCo returned HTTP {response.status_code}")

        data = _parse_json_dict(response)
        if data is None:
            raise BillerUnavailableError("ElectroCo returned invalid JSON")

        if response.status_code == 200 and data.get("status") == "success":
            raw_amount = data.get("amount_egp")
            if raw_amount is None:
                raise BillerUnavailableError("ElectroCo inquiry response missing amount_egp")
            try:
                return Decimal(str(raw_amount)).quantize(Decimal("0.01"))
            except InvalidOperation as exc:
                raise BillerUnavailableError("ElectroCo returned invalid amount_egp") from exc

        error_code = str(data.get("error_code") or "INQUIRY_REJECTED")
        message = str(data.get("message") or "ElectroCo rejected bill inquiry")
        raise BillerInquiryRejectedError(error_code=error_code, message=message)

    def pay(self, request: BillerRequest) -> BillerResponse:
        meter_number = _extract_meter_number(request.input_values)
        amount_str = f"{request.amount.quantize(Decimal('0.01')):.2f}"
        url = f"{self._base_url}/electroco/v1/payments"
        payload = {
            "payment_reference": request.payment_reference,
            "meter_number": meter_number,
            "amount_egp": amount_str,
            "currency": "EGP",
        }
        try:
            response = self._client.post(url, json=payload, timeout=self._timeout_seconds)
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
                failure_reason="Could not connect to ElectroCo",
            )

        if response.status_code >= 500:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason=f"ElectroCo returned HTTP {response.status_code}",
            )

        data = _parse_json_dict(response)
        if data is None:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="ElectroCo returned invalid JSON",
            )

        status = data.get("status")
        if response.status_code == 200 and status == "confirmed":
            biller_txn_id = data.get("biller_txn_id")
            return BillerResponse(
                result=BillerResult.CONFIRMED,
                biller_txn_id=str(biller_txn_id) if biller_txn_id is not None else None,
            )

        if status == "refused":
            error_code = str(data.get("error_code") or "BILLER_REFUSED")
            message = str(data.get("message") or "Payment refused by ElectroCo")
            return BillerResponse(
                result=BillerResult.REFUSED,
                error_code=error_code,
                failure_reason=message,
            )

        return BillerResponse(
            result=BillerResult.NO_ANSWER,
            error_code="INVALID_RESPONSE",
            failure_reason="ElectroCo returned an unrecognized payment response",
        )

    def query_status(self, reference: str) -> BillerResponse:
        url = f"{self._base_url}/electroco/v1/payments/{reference}"
        try:
            response = self._client.get(url, timeout=self._timeout_seconds)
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
                failure_reason="Could not connect to ElectroCo",
            )

        if response.status_code >= 500:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason=f"ElectroCo returned HTTP {response.status_code}",
            )

        if response.status_code == 404:
            data = _parse_json_dict(response)
            error_code = (
                str(data["error_code"])
                if data is not None and data.get("error_code")
                else "PAYMENT_NOT_RECORDED"
            )
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code=error_code,
                failure_reason=f"No payment recorded for reference {reference}",
            )

        data = _parse_json_dict(response)
        if data is None:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="ElectroCo returned invalid JSON",
            )

        status = data.get("status")
        if response.status_code == 200 and status == "confirmed":
            biller_txn_id = data.get("biller_txn_id")
            return BillerResponse(
                result=BillerResult.CONFIRMED,
                biller_txn_id=str(biller_txn_id) if biller_txn_id is not None else None,
            )

        if status == "refused":
            error_code = str(data.get("error_code") or "BILLER_REFUSED")
            message = str(data.get("message") or "Payment refused by ElectroCo")
            return BillerResponse(
                result=BillerResult.REFUSED,
                error_code=error_code,
                failure_reason=message,
            )

        if status == "processing":
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="PAYMENT_PROCESSING",
                failure_reason="Payment is still being processed by ElectroCo",
            )

        if status == "not_found":
            error_code = str(data.get("error_code") or "PAYMENT_NOT_RECORDED")
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code=error_code,
                failure_reason=f"No payment recorded for reference {reference}",
            )

        return BillerResponse(
            result=BillerResult.NO_ANSWER,
            error_code="INVALID_RESPONSE",
            failure_reason="ElectroCo returned an unrecognized status response",
        )
