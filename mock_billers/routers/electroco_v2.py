import asyncio
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from mock_billers.store import PAYMENTS, ElectroCoPayment, save_payment

DEFAULT_SECRET = "dev-electroco-v2-secret"
DEFAULT_DELAY_MS = 200
MAGIC_TIMEOUT_DELAY_MS = 12000

DEFAULT_INQUIRY_AMOUNT_PIASTERS = 35000
MAX_AMOUNT_PIASTERS = 1_000_000_000_000
INACTIVE_METER = "999999999"
MAGIC_REFUSE_METER = "000000422"
MAGIC_TIMEOUT_METER = "000000012"

_STARTING_RECEIPT_NUMBER = 900141
_receipt_counter = _STARTING_RECEIPT_NUMBER

router = APIRouter(prefix="/electroco/v2", tags=["electroco-v2"])


def reset_v2_state() -> None:
    global _receipt_counter
    _receipt_counter = _STARTING_RECEIPT_NUMBER


def _next_receipt_id() -> str:
    global _receipt_counter
    _receipt_counter += 1
    return f"ECV2-{_receipt_counter:06d}"


def _format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _egp_to_piasters(amount_egp: Decimal) -> int:
    return int((amount_egp * Decimal("100")).to_integral_value())


def _piasters_to_egp(amount_piasters: int) -> Decimal:
    return (Decimal(amount_piasters) / Decimal("100")).quantize(Decimal("0.01"))


def _resolve_delay_ms(x_mock_delay_ms: str | None, default_ms: int) -> int:
    if x_mock_delay_ms is None:
        return default_ms
    try:
        delay = int(x_mock_delay_ms)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="X-Mock-Delay-Ms must be an integer") from exc
    return max(0, delay)


def _error_response(status_code: int, error_code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "outcome": "ERROR",
            "error_code": error_code,
            "message": message,
        },
    )


def _verify_signature(
    raw_bytes: bytes,
    x_timestamp: str | None,
    x_signature: str | None,
) -> JSONResponse | None:
    if not x_timestamp or not x_timestamp.strip() or not x_signature or not x_signature.strip():
        return _error_response(
            401,
            "INVALID_SIGNATURE",
            "Missing X-Timestamp or X-Signature header",
        )
    secret = os.getenv("ELECTROCO_V2_SECRET", DEFAULT_SECRET)
    signed_bytes = f"{x_timestamp.strip()}.".encode("utf-8") + raw_bytes
    expected = hmac.new(secret.encode("utf-8"), signed_bytes, hashlib.sha256).hexdigest()
    provided = x_signature.strip().encode("utf-8")
    if not hmac.compare_digest(expected.encode("ascii"), provided):
        return _error_response(401, "INVALID_SIGNATURE", "Invalid request signature")
    return None


def _parse_json_object(raw_bytes: bytes) -> dict[str, object] | None:
    try:
        data = json.loads(raw_bytes)
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


async def _parse_verified_json_request(
    request: Request,
    x_timestamp: str | None,
    x_signature: str | None,
) -> dict[str, object] | JSONResponse:
    raw_bytes = await request.body()
    auth_error = _verify_signature(raw_bytes, x_timestamp, x_signature)
    if auth_error is not None:
        return auth_error

    data = _parse_json_object(raw_bytes)
    if data is None:
        return _error_response(422, "INVALID_REQUEST", "Request body must be a valid JSON object")
    return data


def _require_non_empty_str(data: dict[str, object], field_name: str) -> str | None:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _settled_payload(payment: ElectroCoPayment) -> dict[str, object]:
    confirmed_ts = payment.confirmed_at or datetime.now(UTC)
    return {
        "outcome": "SETTLED",
        "external_ref": payment.reference,
        "provider_receipt_id": payment.biller_txn_id or "",
        "amount_piasters": _egp_to_piasters(payment.amount),
        "settled_at": _format_utc_iso(confirmed_ts),
    }


def _rejected_payload(payment: ElectroCoPayment, message: str) -> dict[str, str]:
    return {
        "outcome": "REJECTED",
        "external_ref": payment.reference,
        "error_code": payment.error_code or "BILL_ALREADY_PAID",
        "message": message,
    }


async def _settle_if_processing(
    payment: ElectroCoPayment,
    *,
    wait_until_ready: bool = False,
) -> None:
    if payment.status != "processing":
        return
    if wait_until_ready and payment.ready_at is not None:
        now = datetime.now(UTC)
        if now < payment.ready_at:
            await asyncio.sleep((payment.ready_at - now).total_seconds())
    payment.status = "confirmed"
    if payment.confirmed_at is None:
        payment.confirmed_at = datetime.now(UTC)


@router.post("/bills/lookup")
async def lookup_bill(
    request: Request,
    x_timestamp: str | None = Header(default=None),
    x_signature: str | None = Header(default=None),
    x_mock_delay_ms: str | None = Header(default=None),
) -> JSONResponse:
    data = await _parse_verified_json_request(request, x_timestamp, x_signature)
    if isinstance(data, JSONResponse):
        return data

    meter_id = _require_non_empty_str(data, "meter_id")
    if meter_id is None:
        return _error_response(422, "INVALID_REQUEST", "Missing required field: meter_id")

    delay_ms = _resolve_delay_ms(x_mock_delay_ms, DEFAULT_DELAY_MS)
    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000)

    if meter_id == INACTIVE_METER:
        return _error_response(
            404,
            "METER_NOT_FOUND",
            f"No active electricity account found for meter {INACTIVE_METER}",
        )

    return JSONResponse(
        status_code=200,
        content={
            "outcome": "OK",
            "meter_id": meter_id,
            "amount_piasters": DEFAULT_INQUIRY_AMOUNT_PIASTERS,
        },
    )


@router.post("/transactions")
async def create_transaction(
    request: Request,
    x_timestamp: str | None = Header(default=None),
    x_signature: str | None = Header(default=None),
    x_mock_delay_ms: str | None = Header(default=None),
    x_mock_outcome: str | None = Header(default=None),
) -> JSONResponse:
    data = await _parse_verified_json_request(request, x_timestamp, x_signature)
    if isinstance(data, JSONResponse):
        return data

    external_ref = _require_non_empty_str(data, "external_ref")
    meter_id = _require_non_empty_str(data, "meter_id")
    if external_ref is None or meter_id is None or "amount_piasters" not in data:
        return _error_response(
            422,
            "INVALID_REQUEST",
            "Required fields: external_ref, meter_id, amount_piasters",
        )

    raw_amount = data["amount_piasters"]
    if (
        isinstance(raw_amount, bool)
        or not isinstance(raw_amount, int)
        or raw_amount <= 0
        or raw_amount > MAX_AMOUNT_PIASTERS
    ):
        return _error_response(
            422,
            "INVALID_AMOUNT",
            f"amount_piasters must be a positive integer up to {MAX_AMOUNT_PIASTERS}",
        )

    existing = PAYMENTS.get(external_ref)
    if existing is not None:
        if existing.status == "refused":
            return JSONResponse(
                status_code=422,
                content=_rejected_payload(
                    existing,
                    f"Invoice for meter {existing.meter} has already been settled",
                ),
            )
        await _settle_if_processing(existing, wait_until_ready=True)
        return JSONResponse(status_code=200, content=_settled_payload(existing))

    amount_egp = _piasters_to_egp(raw_amount)
    is_header_refused = x_mock_outcome is not None and x_mock_outcome.strip().upper() == "REFUSE"
    should_refuse = is_header_refused or meter_id == MAGIC_REFUSE_METER

    if should_refuse:
        delay_ms = _resolve_delay_ms(x_mock_delay_ms, 0)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000)
        refused_payment = save_payment(
            ElectroCoPayment(
                reference=external_ref,
                meter=meter_id,
                amount=amount_egp,
                status="refused",
                error_code="BILL_ALREADY_PAID",
            )
        )
        return JSONResponse(
            status_code=422,
            content=_rejected_payload(
                refused_payment,
                f"Invoice for meter {refused_payment.meter} has already been settled",
            ),
        )

    base_delay_ms = MAGIC_TIMEOUT_DELAY_MS if meter_id == MAGIC_TIMEOUT_METER else DEFAULT_DELAY_MS
    delay_ms = _resolve_delay_ms(x_mock_delay_ms, base_delay_ms)

    now = datetime.now(UTC)
    ready_at = now + timedelta(milliseconds=delay_ms)
    payment = save_payment(
        ElectroCoPayment(
            reference=external_ref,
            meter=meter_id,
            amount=amount_egp,
            status="processing",
            biller_txn_id=_next_receipt_id(),
            ready_at=ready_at,
        )
    )

    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000)

    await _settle_if_processing(payment)
    return JSONResponse(status_code=200, content=_settled_payload(payment))


@router.get("/transactions/{payment_reference}")
async def get_transaction(
    payment_reference: str,
    x_timestamp: str | None = Header(default=None),
    x_signature: str | None = Header(default=None),
    x_mock_delay_ms: str | None = Header(default=None),
) -> JSONResponse:
    auth_error = _verify_signature(b"", x_timestamp, x_signature)
    if auth_error is not None:
        return auth_error

    delay_ms = _resolve_delay_ms(x_mock_delay_ms, DEFAULT_DELAY_MS)
    now = datetime.now(UTC)

    payment = PAYMENTS.get(payment_reference)
    is_still_processing = (
        payment is not None
        and payment.status == "processing"
        and payment.ready_at is not None
        and now < payment.ready_at
    )

    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000)

    if payment is None:
        return JSONResponse(
            status_code=404,
            content={
                "outcome": "NOT_FOUND",
                "external_ref": payment_reference,
                "error_code": "PAYMENT_NOT_RECORDED",
                "message": f"No payment recorded for reference {payment_reference}",
            },
        )

    if payment.status == "refused":
        return JSONResponse(
            status_code=200,
            content=_rejected_payload(
                payment,
                "Payment was rejected by ElectroCo billing engine",
            ),
        )

    if is_still_processing:
        return JSONResponse(
            status_code=200,
            content={
                "outcome": "PENDING",
                "external_ref": payment.reference,
            },
        )

    await _settle_if_processing(payment)
    return JSONResponse(status_code=200, content=_settled_payload(payment))
