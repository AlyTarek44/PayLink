import asyncio
import inspect
import logging
import os
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from mock_billers.topupnet_store import create_topup, finalize_topup, get_topup

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/topupnet/v1", tags=["topupnet"])

CALLBACK_DELAY_MS = 2000
DUPLICATE_GAP_MS = 200

_PHONE_PATTERN = re.compile(r"^01[0-9]{9}$")
_DUPLICATE_PHONE = "01000000002"
_BARRED_PHONE = "01000000099"


class TopUpInquiryRequest(BaseModel):
    phone_number: str


class TopUpPaymentRequest(BaseModel):
    payment_reference: str
    phone_number: str
    amount_egp: str | int | Decimal
    currency: str = "EGP"
    callback_url: str


def _get_callback_token() -> str:
    return os.getenv("TOPUPNET_CALLBACK_TOKEN", "dev-topupnet-token")


def _is_valid_msisdn(phone_number: str) -> bool:
    return bool(_PHONE_PATTERN.fullmatch(phone_number.strip()))


def _parse_positive_amount(raw_amount: str | int | Decimal) -> Decimal | None:
    if isinstance(raw_amount, bool):
        return None
    try:
        amount = Decimal(str(raw_amount))
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= Decimal("0"):
        return None
    try:
        rounded = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    if rounded <= Decimal("0"):
        return None
    return rounded


async def _apply_optional_delay(delay_header: str | None) -> None:
    if not delay_header:
        return
    try:
        delay_ms = int(delay_header.strip())
    except ValueError:
        return
    if delay_ms > 0:
        await asyncio.sleep(delay_ms / 1000.0)


def _resolve_callback_plan(
    phone_number: str,
    callback_count_header: str | None,
    callback_outcome_header: str | None,
) -> tuple[int, str, str | None]:
    count = 2 if phone_number == _DUPLICATE_PHONE else 1
    if callback_count_header:
        try:
            parsed_count = int(callback_count_header.strip())
            if parsed_count >= 1:
                count = parsed_count
        except ValueError:
            pass

    if phone_number == _BARRED_PHONE:
        status = "failed"
        reason: str | None = "SUBSCRIBER_BARRED"
    else:
        status = "success"
        reason = None

    if callback_outcome_header:
        normalized_outcome = callback_outcome_header.strip().lower()
        if normalized_outcome == "failed":
            status = "failed"
            reason = "SUBSCRIBER_BARRED"
        elif normalized_outcome == "success":
            status = "success"
            reason = None

    return count, status, reason


async def send_callback(url: str, token: str, payload: dict[str, Any]) -> None:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                url,
                json=payload,
                headers={"X-Biller-Token": token},
            )
            response.raise_for_status()
    except Exception:
        logger.exception(
            "Failed to deliver TopUpNet callback for payment_reference=%s to %s",
            payload.get("payment_reference"),
            url,
        )


async def _deliver_callbacks(
    payment_reference: str,
    biller_txn_id: str,
    amount_egp: Decimal,
    callback_url: str,
    callback_count: int,
    outcome_status: str,
    reason: str | None,
) -> None:
    if CALLBACK_DELAY_MS > 0:
        await asyncio.sleep(CALLBACK_DELAY_MS / 1000.0)

    processed_at = datetime.now(UTC).isoformat()
    finalize_topup(
        payment_reference=payment_reference,
        status=outcome_status,
        reason=reason,
        processed_at=processed_at,
    )

    payload: dict[str, Any] = {
        "payment_reference": payment_reference,
        "biller_txn_id": biller_txn_id,
        "status": outcome_status,
        "amount_egp": f"{amount_egp:.2f}",
        "reason": reason,
        "processed_at": processed_at,
    }
    token = _get_callback_token()

    for index in range(callback_count):
        if index > 0 and DUPLICATE_GAP_MS > 0:
            await asyncio.sleep(DUPLICATE_GAP_MS / 1000.0)
        maybe_awaitable = send_callback(callback_url, token, dict(payload))
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable


@router.post("/inquiries")
async def inquire_subscriber(
    body: TopUpInquiryRequest,
    x_mock_delay_ms: Annotated[str | None, Header(alias="X-Mock-Delay-Ms")] = None,
) -> JSONResponse:
    await _apply_optional_delay(x_mock_delay_ms)
    phone = body.phone_number.strip()
    if not _is_valid_msisdn(phone):
        return JSONResponse(
            status_code=404,
            content={
                "status": "error",
                "error_code": "INVALID_MSISDN",
                "message": "Subscriber phone number is not registered on TopUpNet",
            },
        )
    return JSONResponse(
        status_code=200,
        content={
            "status": "active",
            "phone_number": phone,
            "operator": "TopUpNet-EG",
            "currency": "EGP",
        },
    )


@router.post("/topups")
async def submit_topup(
    body: TopUpPaymentRequest,
    background_tasks: BackgroundTasks,
    x_mock_delay_ms: Annotated[str | None, Header(alias="X-Mock-Delay-Ms")] = None,
    x_mock_outcome: Annotated[str | None, Header(alias="X-Mock-Outcome")] = None,
    x_mock_callback_count: Annotated[str | None, Header(alias="X-Mock-Callback-Count")] = None,
    x_mock_callback_outcome: Annotated[str | None, Header(alias="X-Mock-Callback-Outcome")] = None,
) -> JSONResponse:
    await _apply_optional_delay(x_mock_delay_ms)
    payment_reference = body.payment_reference.strip()
    phone = body.phone_number.strip()

    forced_refusal = x_mock_outcome is not None and x_mock_outcome.strip().upper() == "REFUSE"
    if forced_refusal or not _is_valid_msisdn(phone):
        return JSONResponse(
            status_code=422,
            content={
                "status": "failed",
                "payment_reference": payment_reference,
                "error_code": "INVALID_MSISDN",
                "message": "Subscriber phone number is not registered on TopUpNet",
            },
        )

    amount = _parse_positive_amount(body.amount_egp)
    if amount is None:
        return JSONResponse(
            status_code=422,
            content={
                "status": "failed",
                "payment_reference": payment_reference,
                "error_code": "INVALID_AMOUNT",
                "message": "Top-up amount_egp must be greater than 0",
            },
        )

    record = create_topup(
        payment_reference=payment_reference,
        phone_number=phone,
        amount_egp=amount,
        currency=body.currency.strip() or "EGP",
    )
    callback_count, outcome_status, reason = _resolve_callback_plan(
        phone_number=phone,
        callback_count_header=x_mock_callback_count,
        callback_outcome_header=x_mock_callback_outcome,
    )
    background_tasks.add_task(
        _deliver_callbacks,
        payment_reference=record.payment_reference,
        biller_txn_id=record.biller_txn_id,
        amount_egp=record.amount_egp,
        callback_url=body.callback_url.strip(),
        callback_count=callback_count,
        outcome_status=outcome_status,
        reason=reason,
    )

    return JSONResponse(
        status_code=202,
        content={
            "status": "accepted",
            "payment_reference": record.payment_reference,
            "biller_txn_id": record.biller_txn_id,
            "message": "Top-up queued for asynchronous execution",
        },
    )


@router.get("/topups/{payment_reference}")
async def get_topup_status(
    payment_reference: str,
    x_mock_delay_ms: Annotated[str | None, Header(alias="X-Mock-Delay-Ms")] = None,
) -> JSONResponse:
    await _apply_optional_delay(x_mock_delay_ms)
    record = get_topup(payment_reference)
    if record is None:
        return JSONResponse(
            status_code=404,
            content={
                "status": "not_found",
                "payment_reference": payment_reference,
                "error_code": "PAYMENT_NOT_RECORDED",
                "message": (f"No top-up recorded for payment reference {payment_reference}"),
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "status": record.status,
            "payment_reference": record.payment_reference,
            "biller_txn_id": record.biller_txn_id,
            "phone_number": record.phone_number,
            "amount_egp": f"{record.amount_egp:.2f}",
            "currency": record.currency,
            "reason": record.reason,
            "processed_at": record.processed_at,
        },
    )
