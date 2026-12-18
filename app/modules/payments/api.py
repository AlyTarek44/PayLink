"""Payment REST endpoints."""

from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from app.broker.factory import build_event_publisher  # Person D: wires Notifications
from app.core.database import get_db
from app.core.errors import NotFoundError, PayLinkError
from app.modules.accounts.accounts_service import AccountsService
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
from app.modules.payments.domain.payment import Payment, PaymentState
from app.modules.payments.idempotency import InMemoryIdempotencyStore
from app.modules.payments.ports import (
    AccountBlockPort,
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

_CENTS = Decimal("0.01")

# Money in EGP: positive, at most 2 decimal places, always stored and returned as 0.00.
MoneyIn = Annotated[
    Decimal,
    Field(gt=Decimal("0"), decimal_places=2),
    AfterValidator(lambda value: value.quantize(_CENTS)),
]

router = APIRouter(prefix="/api/v1/payments", tags=["Payments"])


class CreatePaymentIn(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=64)
    payment_reference: str = Field(min_length=1, max_length=64)
    customer_id: int = Field(gt=0)
    service_code: str = Field(min_length=1, max_length=64)
    input_values: dict[str, str] = Field(default_factory=dict)
    amount: MoneyIn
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
    total: Decimal
    state: str
    rejection_reason: str | None = None
    failure_reason: str | None = None


class InquiryIn(BaseModel):
    customer_id: int = Field(gt=0)
    service_code: str = Field(min_length=1, max_length=64)
    input_values: dict[str, str] = Field(default_factory=dict)
    amount: MoneyIn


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
    amount: MoneyIn
    who: str = Field(default="agent", min_length=1, max_length=255)


class _CatalogTrackingWrapper(CatalogPort):
    """Remembers the last looked-up service so biller dispatch and storage know which one."""

    def __init__(self, inner: CatalogPort) -> None:
        self._inner = inner
        self.last_service_code: str | None = None
        self.last_service_id: int | None = None

    def get_service(self, service_code: str) -> BillerService:
        service = self._inner.get_service(service_code)
        self.last_service_code = service_code
        self.last_service_id = service.service_id
        return service


class _FactoryBillerGateway(BillerGateway):
    """Resolves the biller adapter from BillerFactory using the catalog service's biller_code."""

    def __init__(
        self,
        catalog_tracker: _CatalogTrackingWrapper,
        *,
        factory: BillerFactory | None = None,
        fallback: BillerGateway | None = None,
    ) -> None:
        self._catalog_tracker = catalog_tracker
        self._factory = factory
        self._fallback = fallback if fallback is not None else _DefaultBiller()

    def _adapter_for_current_service(self) -> BillerGateway | None:
        service_code = self._catalog_tracker.last_service_code
        if not service_code:
            return None
        service = self._catalog_tracker.get_service(service_code)
        biller_code = getattr(service, "biller_code", None)
        if not biller_code:
            return None
        factory = self._factory if self._factory is not None else BillerFactory()
        code = str(biller_code)
        compact = code.replace("_", "")
        candidates = (code, code.lower(), compact, compact.lower())
        for candidate in candidates:
            try:
                return factory.for_biller_code(candidate)
            except (BillerError, ValueError):
                continue
        return None

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        adapter = self._adapter_for_current_service()
        if adapter is None:
            return self._fallback.inquire(inquiry)
        return adapter.inquire(inquiry)

    def pay(self, request: BillerRequest) -> BillerResponse:
        adapter = self._adapter_for_current_service()
        if adapter is None:
            return self._fallback.pay(request)
        return adapter.pay(request)

    def query_status(self, reference: str) -> BillerResponse:
        adapter = self._adapter_for_current_service()
        if adapter is None:
            return self._fallback.query_status(reference)
        return adapter.query_status(reference)


def _payment_out(payment: Payment) -> PaymentOut:
    rejection_reason = (
        payment.history[-1].reason
        if payment.state == PaymentState.REJECTED and payment.history
        else None
    )
    failure_reason = next(
        (c.reason for c in reversed(payment.history) if c.to_state == PaymentState.FAILED),
        None,
    )
    return PaymentOut(
        reference=payment.reference,
        customer_id=payment.customer_id,
        amount=payment.amount,
        fee=payment.fee,
        total=payment.amount + payment.fee,
        state=payment.state.value,
        rejection_reason=rejection_reason,
        failure_reason=failure_reason,
    )


# 202 tells the client the payment is still being processed (brief hard case 2).
_PENDING_STATES = {PaymentState.SENT_TO_BILLER, PaymentState.UNKNOWN}

_CREATE_RESPONSES: dict[int | str, dict[str, object]] = {
    200: {"model": PaymentOut, "description": "Replay: the same idempotency key and body"},
    202: {"model": PaymentOut, "description": "Accepted: the biller has not answered yet"},
}


def get_payment_service(
    db: DbSession,
    *,
    service_id: int | None = None,
    agent_id: int | None = None,
    wallet: WalletPort | None = None,
    fees: FeePort | None = None,
    catalog: CatalogPort | None = None,
    biller: BillerGateway | None = None,
    notifications: NotificationPort | None = None,
    account_block: AccountBlockPort | None = None,
) -> PaymentService:
    if db is not None:
        idempotency = SqlIdempotencyStore(db)
        base_catalog = catalog if catalog is not None else CatalogService(db)
        catalog_tracker = _CatalogTrackingWrapper(base_catalog)
        # The payment is stored with the service it paid (Reconciliation groups by biller).
        resolved_service_id: int | Callable[[], int] = (
            service_id if service_id is not None else (lambda: catalog_tracker.last_service_id or 1)
        )
        repository = SqlPaymentRepository(db, service_id=resolved_service_id, agent_id=agent_id)
        resolved_catalog: CatalogPort = catalog_tracker
        resolved_fees: FeePort = (
            fees if fees is not None else FeeService(db, service_lookup=CatalogService(db))
        )
        resolved_wallet: WalletPort = wallet if wallet is not None else WalletService(db)
        resolved_biller: BillerGateway = (
            biller if biller is not None else _FactoryBillerGateway(catalog_tracker)
        )
        # Person D: events go to Notifications (in-process or Redis, see EVENT_BUS).
        if notifications is None:
            notifications = build_event_publisher(db)
        # Velocity breaches block the account through Accounts (FR-19).
        if account_block is None:
            account_block = AccountsService(db)
    else:
        repository = InMemoryPaymentRepository()
        idempotency = InMemoryIdempotencyStore()
        resolved_catalog = catalog if catalog is not None else _DefaultCatalog()
        resolved_fees = fees if fees is not None else _DefaultFees()
        resolved_wallet = wallet if wallet is not None else _NoopWallet()
        resolved_biller = biller if biller is not None else _DefaultBiller()

    return PaymentService(
        repository=repository,
        idempotency_store=idempotency,
        fraud_chain=default_fraud_chain(),
        wallet=resolved_wallet,
        fees=resolved_fees,
        catalog=resolved_catalog,
        biller=resolved_biller,
        notifications=notifications,
        account_block=account_block,
    )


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
    def inquire(self, inquiry: BillInquiry) -> Decimal:
        return Decimal("0.00")

    def pay(self, request: BillerRequest) -> BillerResponse:
        return BillerResponse(
            result=BillerResult.NO_ANSWER,
            failure_reason="BILLER_ADAPTER_MISSING",
        )

    def query_status(self, reference: str) -> BillerResponse:
        return BillerResponse(
            result=BillerResult.NO_ANSWER,
            failure_reason="BILLER_ADAPTER_MISSING",
        )


class _AccountPolicies(NamedTuple):
    is_blocked: bool
    min_payment: Decimal
    max_payment: Decimal
    daily_limit: Decimal
    max_payments: int
    velocity_window_seconds: int
    velocity_block_minutes: int


def _resolve_account_policies(
    db: Session,
    customer_id: int,
    now: datetime,
) -> _AccountPolicies:
    """Read the customer's block status, limits and velocity policy from configuration.

    Fails closed: an unknown customer is a 404, and missing limit or velocity configuration
    refuses the payment (503) instead of paying with looser code values.
    """
    accounts = AccountsService(db)
    account = accounts.get_account(customer_id)
    # Accounts without a level (agents, rows created directly) get the basic limits (FR-1).
    level_str = account.verification_level or "BASIC"
    try:
        limit_policy = accounts.get_limit_policy(level_str)
        velocity_policy = accounts.get_velocity_policy()
    except NotFoundError as exc:
        raise PayLinkError(
            f"Payment limits are not configured: {exc.message}",
            code="POLICY_NOT_CONFIGURED",
            status_code=503,
        ) from exc

    return _AccountPolicies(
        # is_blocked checks blocked_until, so a velocity block ends by itself.
        is_blocked=accounts.is_blocked(customer_id, now),
        min_payment=Decimal(str(limit_policy.min_payment)),
        max_payment=Decimal(str(limit_policy.max_payment)),
        daily_limit=Decimal(str(limit_policy.daily_limit)),
        max_payments=int(velocity_policy.max_payments),
        velocity_window_seconds=int(velocity_policy.window_seconds),
        velocity_block_minutes=int(velocity_policy.block_minutes),
    )


@router.post(
    "",
    response_model=PaymentOut,
    status_code=status.HTTP_201_CREATED,
    responses=_CREATE_RESPONSES,
)
def create_payment(payload: CreatePaymentIn, db: DbSession, response: Response) -> PaymentOut:
    service_id = 1
    try:
        svc_info = CatalogService(db).get_service(payload.service_code)
        service_id = int(getattr(svc_info, "service_id", 1))
    except Exception:
        service_id = 1

    service = get_payment_service(db, service_id=service_id, agent_id=payload.agent_id)
    now = datetime.now(timezone.utc)
    policies = _resolve_account_policies(db, payload.customer_id, now)
    request = PaymentRequest(
        idempotency_key=payload.idempotency_key,
        payment_reference=payload.payment_reference,
        customer_id=payload.customer_id,
        service_code=payload.service_code,
        input_values=payload.input_values,
        amount=payload.amount,
        is_blocked=policies.is_blocked,
        min_payment=policies.min_payment,
        max_payment=policies.max_payment,
        daily_limit=policies.daily_limit,
        max_payments=policies.max_payments,
        velocity_window_seconds=policies.velocity_window_seconds,
        velocity_block_minutes=policies.velocity_block_minutes,
        agent_id=payload.agent_id,
    )
    replay = service.find_replay(request)
    if replay is not None:
        response.status_code = status.HTTP_200_OK
        return _payment_out(replay)

    payment = service.create_and_pay(request, now=now)
    if payment.state in _PENDING_STATES:
        response.status_code = status.HTTP_202_ACCEPTED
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
    inquiry = BillInquiry(input_values=payload.input_values, amount_due=payload.amount)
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


@router.post(
    "/agent-pay",
    response_model=PaymentOut,
    status_code=status.HTTP_201_CREATED,
    responses=_CREATE_RESPONSES,
)
def create_agent_payment(payload: AgentPaymentIn, db: DbSession, response: Response) -> PaymentOut:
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
        response,
    )
