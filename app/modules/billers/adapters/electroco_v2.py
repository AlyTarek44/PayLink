import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

import httpx

from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.errors import BillerInquiryRejectedError, BillerUnavailableError
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry


def egp_to_piasters(amount_egp: Decimal) -> int:
    if not isinstance(amount_egp, Decimal) or not amount_egp.is_finite():
        raise ValueError("amount_egp must be a finite Decimal")
    return int((amount_egp * Decimal("100")).to_integral_value())


def piasters_to_egp(amount_piasters: int) -> Decimal:
    if isinstance(amount_piasters, bool) or not isinstance(amount_piasters, int):
        raise ValueError("amount_piasters must be an integer")
    try:
        return (Decimal(amount_piasters) / Decimal("100")).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError("amount_piasters exceeds Decimal precision") from exc


def sign_request(secret: str, timestamp: str, raw_body: str) -> str:
    message = f"{timestamp}.{raw_body}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _default_clock() -> datetime:
    return datetime.now(UTC)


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


def _extract_error_fields(
    data: dict[str, object] | None,
    default_code: str,
    default_message: str,
) -> tuple[str, str]:
    if data is None:
        return default_code, default_message
    error_code = str(data.get("error_code") or default_code)
    message = str(data.get("message") or default_message)
    return error_code, message


def _confirmed_response(data: dict[str, object]) -> BillerResponse:
    receipt_id = data.get("provider_receipt_id")
    return BillerResponse(
        result=BillerResult.CONFIRMED,
        biller_txn_id=str(receipt_id) if receipt_id is not None else None,
    )


class ElectroCoV2Adapter(BillerAdapter):
    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        secret: str,
        client: httpx.Client | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._secret = secret
        self._clock = clock if clock is not None else _default_clock
        self._client = (
            client
            if client is not None
            else httpx.Client(base_url=self._base_url, timeout=self._timeout_seconds)
        )

    def _timeout_message(self) -> str:
        seconds_label = _format_timeout_seconds(self._timeout_seconds)
        return f"Biller did not respond within {seconds_label} seconds"

    def _current_timestamp(self) -> str:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _signed_headers(self, raw_body: str, *, include_content_type: bool) -> dict[str, str]:
        timestamp = self._current_timestamp()
        signature = sign_request(self._secret, timestamp, raw_body)
        headers: dict[str, str] = {}
        if include_content_type:
            headers["Content-Type"] = "application/json"
        headers["X-Timestamp"] = timestamp
        headers["X-Signature"] = signature
        return headers

    def _post_signed_json(self, path: str, payload: dict[str, object]) -> httpx.Response:
        # Serialize once so the exact sent bytes match the signed string.
        raw_body = json.dumps(payload, separators=(",", ":"))
        headers = self._signed_headers(raw_body, include_content_type=True)
        return self._client.post(
            f"{self._base_url}{path}",
            content=raw_body.encode("utf-8"),
            headers=headers,
            timeout=self._timeout_seconds,
        )

    def _get_signed(self, path: str) -> httpx.Response:
        headers = self._signed_headers("", include_content_type=False)
        return self._client.get(
            f"{self._base_url}{path}",
            headers=headers,
            timeout=self._timeout_seconds,
        )

    def _execute_response(
        self,
        call: Callable[[], httpx.Response],
        *,
        allow_non_json_statuses: frozenset[int] = frozenset(),
    ) -> tuple[int, dict[str, object] | None] | BillerResponse:
        try:
            response = call()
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
        if data is None and response.status_code not in allow_non_json_statuses:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="ElectroCo returned invalid JSON",
            )

        return response.status_code, data

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        meter_number = _extract_meter_number(inquiry.input_values)
        try:
            response = self._post_signed_json(
                "/electroco/v2/bills/lookup",
                {"meter_id": meter_number},
            )
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise BillerUnavailableError("ElectroCo inquiry service is unavailable") from exc

        if response.status_code >= 500:
            raise BillerUnavailableError(f"ElectroCo returned HTTP {response.status_code}")

        data = _parse_json_dict(response)
        if data is None:
            raise BillerUnavailableError("ElectroCo returned invalid JSON")

        if response.status_code == 200 and data.get("outcome") == "OK":
            raw_piasters = data.get("amount_piasters")
            if (
                isinstance(raw_piasters, bool)
                or not isinstance(raw_piasters, int)
                or raw_piasters < 0
            ):
                raise BillerUnavailableError("ElectroCo returned invalid amount_piasters")
            try:
                return piasters_to_egp(raw_piasters)
            except ValueError as exc:
                raise BillerUnavailableError("ElectroCo returned invalid amount_piasters") from exc

        error_code, message = _extract_error_fields(
            data,
            "INQUIRY_REJECTED",
            "ElectroCo rejected bill inquiry",
        )
        raise BillerInquiryRejectedError(error_code=error_code, message=message)

    def pay(self, request: BillerRequest) -> BillerResponse:
        meter_number = _extract_meter_number(request.input_values)
        payload: dict[str, object] = {
            "external_ref": request.payment_reference,
            "meter_id": meter_number,
            "amount_piasters": egp_to_piasters(request.amount),
        }
        result = self._execute_response(
            lambda: self._post_signed_json("/electroco/v2/transactions", payload)
        )
        if isinstance(result, BillerResponse):
            return result

        status_code, data = result
        if data is None:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="ElectroCo returned invalid JSON",
            )

        if status_code == 401:
            error_code, message = _extract_error_fields(
                data,
                "INVALID_SIGNATURE",
                "ElectroCo rejected request signature",
            )
            return BillerResponse(
                result=BillerResult.REFUSED,
                error_code=error_code,
                failure_reason=message,
            )

        outcome = data.get("outcome")
        if status_code == 200 and outcome == "SETTLED":
            return _confirmed_response(data)

        if status_code == 422 and outcome == "REJECTED":
            error_code, message = _extract_error_fields(
                data,
                "BILLER_REFUSED",
                "Payment refused by ElectroCo",
            )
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
        result = self._execute_response(
            lambda: self._get_signed(f"/electroco/v2/transactions/{reference}"),
            allow_non_json_statuses=frozenset({401, 404}),
        )
        if isinstance(result, BillerResponse):
            return result

        status_code, data = result
        if status_code == 401:
            # Never return REFUSED on re-query for a signature error.
            error_code, message = _extract_error_fields(
                data,
                "INVALID_SIGNATURE",
                "ElectroCo rejected request signature",
            )
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code=error_code,
                failure_reason=message,
            )

        if status_code == 404:
            error_code, _ = _extract_error_fields(
                data,
                "PAYMENT_NOT_RECORDED",
                f"No payment recorded for reference {reference}",
            )
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code=error_code,
                failure_reason=f"No payment recorded for reference {reference}",
            )

        if data is None:
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="INVALID_RESPONSE",
                failure_reason="ElectroCo returned invalid JSON",
            )

        outcome = data.get("outcome")
        if status_code == 200 and outcome == "SETTLED":
            return _confirmed_response(data)

        if outcome == "REJECTED":
            error_code, message = _extract_error_fields(
                data,
                "BILLER_REFUSED",
                "Payment refused by ElectroCo",
            )
            return BillerResponse(
                result=BillerResult.REFUSED,
                error_code=error_code,
                failure_reason=message,
            )

        if outcome == "PENDING":
            return BillerResponse(
                result=BillerResult.NO_ANSWER,
                error_code="PAYMENT_PROCESSING",
                failure_reason="Payment is still being processed by ElectroCo",
            )

        if outcome == "NOT_FOUND":
            error_code, _ = _extract_error_fields(
                data,
                "PAYMENT_NOT_RECORDED",
                f"No payment recorded for reference {reference}",
            )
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
