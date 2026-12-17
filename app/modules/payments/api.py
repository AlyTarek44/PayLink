"""Payment REST endpoints."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.audit.service import AuditService
from app.modules.billers.types import BillerResponse, BillerResult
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


class _DefaultCatalog(CatalogPort):
    def get_service(self, service_code: str) -> BillerService:
        return BillerService(service_id=1, service_code=service_code)


class _DefaultFees(FeePort):
    def calculate_fee(self, service_id: int, amount: Decimal, at: datetime) -> Decimal:
        return Decimal("0.00")

    def calculate_commission(self, fee: Decimal) -> Decimal:
        return Decimal("0.00")


class _NoopWallet(WalletPort):
    def hold_funds(self, customer_id: int, payment_reference: str, amount: Decimal) -> Hold:
        return Hold(payment_reference=payment_reference, amount=amount)

    def capture_hold(self, payment_reference: str) -> None:
        return None

    def release_hold(self, payment_reference: str, reason: str) -> None:
        return None

    def transfer_commission(self, payment_reference: str, agent_id: int, amount: Decimal) -> None:
        return None

    def credit_fee_income(self, payment_reference: str, amount: Decimal) -> None:
        return None


class _DefaultBiller(BillerGateway):
    def inquire(self, inquiry) -> Decimal:
        return Decimal("0.00")

    def pay(self, request) -> BillerResponse:
        return BillerResponse(
            result=BillerResult.CONFIRMED, biller_txn_id=request.payment_reference
        )

    def query_status(self, reference: str) -> BillerResponse:
        return BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id=reference)


def _payment_out(payment: Payment) -> PaymentOut:
    return PaymentOut(
        reference=payment.reference,
        customer_id=payment.customer_id,
        amount=payment.amount,
        fee=payment.fee,
        state=payment.state.value,
    )


def get_payment_service(
    db: DbSession,
    *,
    wallet: WalletPort | None = None,
    fees: FeePort | None = None,
    catalog: CatalogPort | None = None,
    biller: BillerGateway | None = None,
    notifications: NotificationPort | None = None,
) -> PaymentService:
    repository = SqlPaymentRepository(db) if db is not None else InMemoryPaymentRepository()
    idempotency = SqlIdempotencyStore(db) if db is not None else InMemoryIdempotencyStore()
    return PaymentService(
        repository=repository,
        idempotency_store=idempotency,
        fraud_chain=default_fraud_chain(),
        wallet=wallet or _NoopWallet(),
        fees=fees or _DefaultFees(),
        catalog=catalog or _DefaultCatalog(),
        biller=biller or _DefaultBiller(),
        notifications=notifications,
    )


@router.post("", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def create_payment(payload: CreatePaymentIn, db: DbSession) -> PaymentOut:
    service = get_payment_service(db)
    payment = service.create_and_pay(
        PaymentRequest(
            idempotency_key=payload.idempotency_key,
            payment_reference=payload.payment_reference,
            customer_id=payload.customer_id,
            service_code=payload.service_code,
            input_values=payload.input_values,
            amount=payload.amount,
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
