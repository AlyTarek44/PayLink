import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator

from mock_billers.store import (
    ElectroCoPayment,
    get_payment,
    next_biller_txn_id,
    save_payment,
)

DEFAULT_DELAY_MS = 200
MAGIC_TIMEOUT_DELAY_MS = 12000

DEFAULT_INQUIRY_AMOUNT = Decimal("350.00")
INACTIVE_METER = "999999999"
MAGIC_REFUSE_METER = "000000422"
MAGIC_TIMEOUT_METER = "000000012"

router = APIRouter(prefix="/electroco/v1", tags=["electroco"])


class InquiryRequest(BaseModel):
    meter_number: str


class PaymentRequest(BaseModel):
    payment_reference: str
    meter_number: str
    amount_egp: Decimal
    currency: str = "EGP"

    @field_validator("amount_egp", mode="before")
    @classmethod
    def validate_decimal_amount(cls, value: object) -> Decimal:
        if isinstance(value, float):
            raise ValueError("amount_egp must be passed as a decimal string, not a float")
        try:
            return Decimal(str(value)).quantize(Decimal("0.01"))
        except InvalidOperation as exc:
            raise ValueError("amount_egp must be a valid decimal string") from exc


def _format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_delay_ms(x_mock_delay_ms: str | None, default_ms: int) -> int:
    if x_mock_delay_ms is None:
        return default_ms
    try:
        delay = int(x_mock_delay_ms)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="X-Mock-Delay-Ms must be an integer") from exc
    return max(0, delay)


def _confirmed_payload(payment: ElectroCoPayment) -> dict[str, str]:
    confirmed_ts = payment.confirmed_at or datetime.now(UTC)
    return {
        "status": "confirmed",
        "payment_reference": payment.reference,
        "biller_txn_id": payment.biller_txn_id or "",
        "meter_number": payment.meter,
        "amount_egp": f"{payment.amount:.2f}",
        "currency": "EGP",
        "confirmed_at": _format_utc_iso(confirmed_ts),
    }


def _post_refused_payload(payment: ElectroCoPayment) -> dict[str, str]:
    return {
        "status": "refused",
        "payment_reference": payment.reference,
        "error_code": payment.error_code or "BILL_ALREADY_PAID",
        "message": f"Invoice for meter {payment.meter} has already been settled",
    }


def _get_refused_payload(payment: ElectroCoPayment) -> dict[str, str]:
    return {
        "status": "refused",
        "payment_reference": payment.reference,
        "error_code": payment.error_code or "BILL_ALREADY_PAID",
        "message": "Payment was rejected by ElectroCo billing engine",
    }


@router.post("/inquiries")
async def create_inquiry(
    payload: InquiryRequest,
    x_mock_delay_ms: str | None = Header(default=None),
) -> JSONResponse:
    delay_ms = _resolve_delay_ms(x_mock_delay_ms, DEFAULT_DELAY_MS)
    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000)

    if payload.meter_number == INACTIVE_METER:
        return JSONResponse(
            status_code=404,
            content={
                "status": "error",
                "error_code": "METER_NOT_FOUND",
                "message": f"No active electricity account found for meter {INACTIVE_METER}",
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "status": "success",
            "meter_number": payload.meter_number,
            "amount_egp": f"{DEFAULT_INQUIRY_AMOUNT:.2f}",
            "currency": "EGP",
        },
    )


@router.post("/payments")
async def create_payment(
    payload: PaymentRequest,
    x_mock_delay_ms: str | None = Header(default=None),
    x_mock_outcome: str | None = Header(default=None),
) -> JSONResponse:
    existing = get_payment(payload.payment_reference)
    if existing is not None:
        if existing.status == "refused":
            return JSONResponse(status_code=422, content=_post_refused_payload(existing))
        if existing.status == "processing":
            now = datetime.now(UTC)
            if existing.ready_at is not None and now < existing.ready_at:
                await asyncio.sleep((existing.ready_at - now).total_seconds())
            existing.status = "confirmed"
            if existing.confirmed_at is None:
                existing.confirmed_at = datetime.now(UTC)
        return JSONResponse(status_code=200, content=_confirmed_payload(existing))

    is_header_refused = x_mock_outcome is not None and x_mock_outcome.strip().upper() == "REFUSE"
    should_refuse = is_header_refused or payload.meter_number == MAGIC_REFUSE_METER

    if should_refuse:
        delay_ms = _resolve_delay_ms(x_mock_delay_ms, 0)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000)
        refused_payment = save_payment(
            ElectroCoPayment(
                reference=payload.payment_reference,
                meter=payload.meter_number,
                amount=payload.amount_egp,
                status="refused",
                error_code="BILL_ALREADY_PAID",
            )
        )
        return JSONResponse(status_code=422, content=_post_refused_payload(refused_payment))

    base_delay_ms = (
        MAGIC_TIMEOUT_DELAY_MS if payload.meter_number == MAGIC_TIMEOUT_METER else DEFAULT_DELAY_MS
    )
    delay_ms = _resolve_delay_ms(x_mock_delay_ms, base_delay_ms)

    now = datetime.now(UTC)
    ready_at = now + timedelta(milliseconds=delay_ms)
    payment = save_payment(
        ElectroCoPayment(
            reference=payload.payment_reference,
            meter=payload.meter_number,
            amount=payload.amount_egp,
            status="processing",
            biller_txn_id=next_biller_txn_id(now),
            ready_at=ready_at,
        )
    )

    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000)

    payment.status = "confirmed"
    payment.confirmed_at = datetime.now(UTC)
    return JSONResponse(status_code=200, content=_confirmed_payload(payment))


@router.get("/payments/{payment_reference}")
async def get_payment_status(
    payment_reference: str,
    x_mock_delay_ms: str | None = Header(default=None),
) -> JSONResponse:
    delay_ms = _resolve_delay_ms(x_mock_delay_ms, DEFAULT_DELAY_MS)
    now = datetime.now(UTC)

    payment = get_payment(payment_reference)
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
                "status": "not_found",
                "payment_reference": payment_reference,
                "error_code": "PAYMENT_NOT_RECORDED",
                "message": f"No payment recorded for reference {payment_reference}",
            },
        )

    if payment.status == "refused":
        return JSONResponse(status_code=200, content=_get_refused_payload(payment))

    if is_still_processing:
        return JSONResponse(
            status_code=200,
            content={
                "status": "processing",
                "payment_reference": payment.reference,
            },
        )

    if payment.status == "processing":
        payment.status = "confirmed"
        if payment.confirmed_at is None:
            payment.confirmed_at = datetime.now(UTC)

    return JSONResponse(status_code=200, content=_confirmed_payload(payment))
