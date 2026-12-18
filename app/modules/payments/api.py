"""Payment REST endpoints."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.broker.factory import build_event_publisher  # Person D: wires Notifications
from app.core.database import get_db
from app.modules.accounts.wallet_service import WalletService
from app.modules.audit.service import AuditService
from app.modules.billers.errors import (
    BillerError,
    BillerInquiryRejectedError,
    BillerUnavailableError,
    InquiryNotSupportedError,
)
from app.modules.billers.factory import BillerFactory
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry
from app.modules.catalog.service import CatalogService
from app.modules.fees.service import FeeService
from app.modules.fraud.chain import default_fraud_chain
from app.modules.payments.domain.payment import Payment
from app.modules.payments.idempotency import InMemoryIdempotencyStore
from app.modules.payments.ports import (
    BillerGateway,
    CatalogPort,
    FeePort,
    NotificationPort,
    WalletPort,
)
from app.modules.payments.repository import InMemoryPaymentRepository
from app.modules.payments.service import PaymentRequest, PaymentService
from app.modules.payments.sql_repository import SqlIdempotencyStore, SqlPaymentRepository
from app.modules.payments.types import BillerService, Hold

DbSession = Annotated[Session, Depends(get_db)]

router = APIRouter(prefix="/api/v1/payments", tags=["Payments"])


class CreatePaymentIn(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=64)
    payment_reference: str = Field(min_length=1, max_length=64)
    customer_id: int = Field(gt=0)
    service_code: str = Field(min_length=1, max_length=64)
    input_values: dict[str, str] = Field(default_factory=dict)
    amount: Decimal = Field(gt=Decimal("0"))
    agent_id: int | None = None
    who: str = Field(default="api", min_length=1, max_length=255)


class ApplyBillerResultIn(BaseModel):
    result: BillerResult
    biller_txn_id: str | None = None
    failure_reason: str | None = None
    agent_id: int | None = None
    who: str = Field(default="reconciliation", min_length=1, max_length=255)


class PaymentOut(BaseModel):
    reference: str
    customer_id: int
    amount: Decimal
    fee: Decimal
    state: str


class InquiryIn(BaseModel):
    customer_id: int = Field(gt=0)
    service_code: str = Field(min_length=1, max_length=64)
    input_values: dict[str, str] = Field(default_factory=dict)
    amount: Decimal = Field(gt=Decimal("0"))


class InquiryOut(BaseModel):
    service_code: str
    service_id: int
    amount_due: Decimal
    fee: Decimal
    total: Decimal
    biller_amount: Decimal


class StateChangeOut(BaseModel):
    from_state: str | None
    to_state: str
    reason: str


class AgentPaymentIn(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=64)
    payment_reference: str = Field(min_length=1, max_length=64)
    customer_id: int = Field(gt=0)
    agent_id: int = Field(gt=0)
    service_code: str = Field(min_length=1, max_length=64)
    input_values: dict[str, str] = Field(default_factory=dict)
    amount: Decimal = Field(gt=Decimal("0"))
    who: str = Field(default="agent", min_length=1, max_length=255)


@router.post("", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def create_payment(payload: CreatePaymentIn, db: DbSession) -> PaymentOut:
    service_id = 1
    try:
        svc_info = CatalogService(db).get_service(payload.service_code)
        service_id = int(getattr(svc_info, "service_id", 1))
    except Exception:
        service_id = 1

    service = get_payment_service(db, service_id=service_id, agent_id=payload.agent_id)
    is_blocked, min_payment, max_payment, daily_limit, max_payments, velocity_window_seconds = (
        _resolve_account_policies(db, payload.customer_id)
    )
    payment = service.create_and_pay(
        PaymentRequest(
            idempotency_key=payload.idempotency_key,
            payment_reference=payload.payment_reference,
            customer_id=payload.customer_id,
            service_code=payload.service_code,
            input_values=payload.input_values,
            amount=payload.amount,
            is_blocked=is_blocked,
            min_payment=min_payment,
            max_payment=max_payment,
            daily_limit=daily_limit,
            max_payments=max_payments,
            velocity_window_seconds=velocity_window_seconds,
            agent_id=payload.agent_id,
        ),
        now=datetime.now(timezone.utc),
    )
    AuditService(db).record(
        who=payload.who,
        why="Create payment via API",
        action="PAYMENT_CREATE",
        target_reference=payment.reference,
    )
    db.commit()
    return _payment_out(payment)


@router.get("/{payment_reference}", response_model=PaymentOut)
def get_payment(payment_reference: str, db: DbSession) -> PaymentOut:
    payment = SqlPaymentRepository(db).get_by_reference(payment_reference)
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found")
    return _payment_out(payment)


@router.post("/{payment_reference}/biller-result", response_model=PaymentOut)
def apply_biller_result(
    payment_reference: str, payload: ApplyBillerResultIn, db: DbSession
) -> PaymentOut:
    service = get_payment_service(db)
    try:
        payment = service.apply_biller_result(
            payment_reference,
            BillerResponse(
                result=payload.result,
                biller_txn_id=payload.biller_txn_id,
                failure_reason=payload.failure_reason,
            ),
            agent_id=payload.agent_id,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found"
        ) from exc
    AuditService(db).record(
        who=payload.who,
        why="Apply biller result",
        action="PAYMENT_BILLER_RESULT",
        target_reference=payment.reference,
    )
    db.commit()
    return _payment_out(payment)


@router.post("/inquiry", response_model=InquiryOut)
def inquire_payment(payload: InquiryIn, db: DbSession) -> InquiryOut:
    now = datetime.now(timezone.utc)
    service = get_payment_service(db)
    catalog_service = service._catalog.get_service(payload.service_code)
    fee = service._fees.calculate_fee(catalog_service.service_id, payload.amount, now)
    total = payload.amount + fee
    inquiry = BillInquiry(
        id=0,
        customer_id=payload.customer_id,
        service_id=catalog_service.service_id,
        input_values=payload.input_values,
        amount_due=payload.amount,
        fee=fee,
        total=total,
        inquired_at=now,
    )
    try:
        biller_amount = service._biller.inquire(inquiry)
    except InquiryNotSupportedError as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except BillerInquiryRejectedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except BillerUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return InquiryOut(
        service_code=payload.service_code,
        service_id=catalog_service.service_id,
        amount_due=payload.amount,
        fee=fee,
        total=total,
        biller_amount=biller_amount,
    )


@router.get("/{payment_reference}/history", response_model=list[StateChangeOut])
def get_payment_history(payment_reference: str, db: DbSession) -> list[StateChangeOut]:
    payment = SqlPaymentRepository(db).get_by_reference(payment_reference)
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found")
    return [
        StateChangeOut(
            from_state=item.from_state.value if item.from_state else None,
            to_state=item.to_state.value,
            reason=item.reason,
        )
        for item in payment.history
    ]


@router.post("/agent-pay", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def create_agent_payment(payload: AgentPaymentIn, db: DbSession) -> PaymentOut:
    return create_payment(
        CreatePaymentIn(
            idempotency_key=payload.idempotency_key,
            payment_reference=payload.payment_reference,
            customer_id=payload.customer_id,
            service_code=payload.service_code,
            input_values=payload.input_values,
            amount=payload.amount,
            agent_id=payload.agent_id,
            who=payload.who,
        ),
        db,
    )
