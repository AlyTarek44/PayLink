import hmac
import logging
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from app.modules.billers.types import BillerResponse, BillerResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CallbackContext:
    biller_request_id: int
    amount: Decimal
    payment_is_final: bool


class CallbackRepository(Protocol):
    def find_topupnet_request(
        self, payment_reference: str
    ) -> CallbackContext | None: ...

    def has_first_callback(self, biller_request_id: int) -> bool: ...

    def save_callback(
        self,
        biller_request_id: int,
        result: BillerResult,
        raw_payload: dict[str, Any],
        is_duplicate: bool,
    ) -> None: ...


@dataclass(frozen=True)
class CallbackOutcome:
    http_status: int
    body: dict[str, str]


ApplyBillerResult = Callable[[str, BillerResponse], Any]


def _error_outcome(http_status: int, error_code: str, message: str) -> CallbackOutcome:
    return CallbackOutcome(
        http_status=http_status,
        body={
            "status": "error",
            "error_code": error_code,
            "message": message,
        },
    )


def _parse_positive_decimal(raw_value: object) -> Decimal | None:
    if isinstance(raw_value, bool) or not isinstance(raw_value, (str, int, float)):
        return None
    try:
        amount = Decimal(str(raw_value))
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= Decimal("0"):
        return None
    return amount


def _clean_optional_str(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    cleaned = str(raw_value).strip()
    return cleaned if cleaned else None


def _build_biller_response(status: str, payload: dict[str, Any]) -> BillerResponse:
    if status == "success":
        return BillerResponse(
            result=BillerResult.CONFIRMED,
            biller_txn_id=_clean_optional_str(payload.get("biller_txn_id")),
        )
    reason = _clean_optional_str(payload.get("reason")) or "UNKNOWN_REASON"
    return BillerResponse(
        result=BillerResult.REFUSED,
        error_code=reason,
        failure_reason=f"TopUpNet refused top-up: {reason}",
    )


class TopUpNetCallbackHandler:
    def __init__(
        self,
        repository: CallbackRepository,
        apply_biller_result: ApplyBillerResult,
        expected_token: str,
    ) -> None:
        self._repository = repository
        self._apply_biller_result = apply_biller_result
        self._expected_token = expected_token

    def _is_valid_token(self, token: str | None) -> bool:
        if not token or not self._expected_token:
            return False
        return hmac.compare_digest(token, self._expected_token)

    def handle(self, token: str | None, payload: object) -> CallbackOutcome:
        # 1. Verify authentication token before inspecting payload or storage
        if not self._is_valid_token(token):
            return _error_outcome(
                401,
                "INVALID_CALLBACK_TOKEN",
                "Missing or invalid callback token",
            )

        # 2. Validate JSON object shape and required top-level fields
        if not isinstance(payload, dict):
            return _error_outcome(
                400,
                "MALFORMED_PAYLOAD",
                "Callback payload must be a JSON object",
            )

        raw_reference = payload.get("payment_reference")
        raw_status = payload.get("status")
        if (
            not isinstance(raw_reference, str)
            or not raw_reference.strip()
            or not isinstance(raw_status, str)
            or "amount_egp" not in payload
            or payload["amount_egp"] is None
        ):
            return _error_outcome(
                400,
                "MALFORMED_PAYLOAD",
                "Callback payload requires payment_reference, status, and amount_egp",
            )

        payment_reference = raw_reference.strip()
        status = raw_status.strip()

        # 3. Verify payment_reference exists and belongs to a TopUpNet request
        context = self._repository.find_topupnet_request(payment_reference)
        if context is None:
            return _error_outcome(
                404,
                "UNKNOWN_PAYMENT_REFERENCE",
                f"Unknown TopUpNet payment reference: {payment_reference}",
            )

        # 4. Validate callback status value
        if status not in {"success", "failed"}:
            return _error_outcome(
                422,
                "INVALID_CALLBACK_STATUS",
                f"Unsupported callback status: {status}",
            )

        # 5. Validate amount_egp as positive Decimal matching stored request amount
        callback_amount = _parse_positive_decimal(payload["amount_egp"])
        if callback_amount is None:
            return _error_outcome(
                422,
                "INVALID_CALLBACK_AMOUNT",
                "Callback amount_egp must be a positive decimal number",
            )

        if callback_amount != context.amount:
            return _error_outcome(
                422,
                "AMOUNT_MISMATCH",
                "Callback amount_egp does not match payment request amount",
            )

        response = _build_biller_response(status, payload)

        # 6. Ignore duplicate callback or already-finalized payment
        is_duplicate = (
            self._repository.has_first_callback(context.biller_request_id)
            or context.payment_is_final
        )
        if is_duplicate:
            self._repository.save_callback(
                context.biller_request_id,
                response.result,
                dict(payload),
                is_duplicate=True,
            )
            logger.info(
                "Ignored duplicate TopUpNet callback for payment_reference=%s",
                payment_reference,
            )
            return CallbackOutcome(
                http_status=200,
                body={
                    "status": "duplicate_ignored",
                    "payment_reference": payment_reference,
                },
            )

        # 7. Apply first valid result before persisting the callback record
        self._apply_biller_result(payment_reference, response)
        self._repository.save_callback(
            context.biller_request_id,
            response.result,
            dict(payload),
            is_duplicate=False,
        )
        return CallbackOutcome(
            http_status=200,
            body={
                "status": "acknowledged",
                "payment_reference": payment_reference,
            },
        )