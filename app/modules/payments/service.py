import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from app.core.errors import ConflictError, InsufficientFundsError
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult
from app.modules.fraud.chain import FraudChain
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
from app.modules.payments.repository import DuplicatePaymentError, PaymentRepository
from app.modules.payments.types import FraudContext, RejectionReason


@dataclass(frozen=True, slots=True)
class PaymentRequest:
    idempotency_key: str
    payment_reference: str
    customer_id: int
    service_code: str
    input_values: dict[str, str]
    amount: Decimal
    is_blocked: bool = False
    min_payment: Decimal = Decimal("1.00")
    max_payment: Decimal = Decimal("100000.00")
    daily_limit: Decimal = Decimal("250000.00")
    max_payments: int = 10
    velocity_window_seconds: int = 3600
    velocity_block_minutes: int = 10
    agent_id: int | None = None


class PaymentService:
    """Orchestrates payment creation, fraud checks, wallet holds, and biller execution."""

    def __init__(
        self,
        *,
        repository: PaymentRepository,
        idempotency_store: InMemoryIdempotencyStore,
        fraud_chain: FraudChain,
        wallet: WalletPort,
        fees: FeePort,
        catalog: CatalogPort,
        biller: BillerGateway,
        notifications: NotificationPort | None = None,
        account_block: AccountBlockPort | None = None,
    ) -> None:
        self._repository = repository
        self._idempotency = idempotency_store
        self._fraud_chain = fraud_chain
        self._wallet = wallet
        self._fees = fees
        self._catalog = catalog
        self._biller = biller
        self._notifications = notifications
        self._account_block = account_block

    @staticmethod
    def _hash_request(request: PaymentRequest) -> str:
        payload = {
            "payment_reference": request.payment_reference,
            "customer_id": request.customer_id,
            "service_code": request.service_code,
            "input_values": request.input_values,
            "amount": str(request.amount),
            "agent_id": request.agent_id,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _event_name_for_state(state: PaymentState) -> str:
        if state == PaymentState.COMPLETED:
            return "PAYMENT_COMPLETED"
        if state in {PaymentState.FAILED, PaymentState.REFUNDED, PaymentState.REJECTED}:
            return "PAYMENT_FAILED"
        return "PAYMENT_PROCESSING"

    @staticmethod
    def _failure_reason_for_payment(payment: Payment) -> str | None:
        if payment.state not in {PaymentState.FAILED, PaymentState.REFUNDED, PaymentState.REJECTED}:
            return None
        for entry in reversed(payment.history):
            if entry.to_state == PaymentState.FAILED and entry.reason:
                return entry.reason
        if payment.history:
            return payment.history[-1].reason
        return None

    def _publish_status(self, payment: Payment) -> None:
        if self._notifications is not None:
            total = payment.amount + payment.fee
            self._notifications.publish(
                self._event_name_for_state(payment.state),
                {
                    "event_id": str(uuid.uuid4()),
                    "payment_reference": payment.reference,
                    "customer_id": payment.customer_id,
                    "state": payment.state.value,
                    "amount": str(payment.amount),
                    "fee": str(payment.fee),
                    "total": str(total),
                    "failure_reason": self._failure_reason_for_payment(payment),
                },
            )

    def _find_replay(self, idempotency_key: str, request_hash: str) -> Payment | None:
        """Return the stored payment for a repeated key, or None for a new key."""
        existing_ref = self._idempotency.get(idempotency_key, request_hash)
        if existing_ref is None:
            return None
        return self._repository.get_by_reference(existing_ref)

    def _claim(self, payment: Payment, idempotency_key: str, request_hash: str) -> None:
        """Store the payment and its key before any money moves (hard case 1).

        A duplicate that slipped past the first lookup fails here with DuplicatePaymentError,
        so it can never hold funds or call the biller a second time.
        """
        self._repository.create(payment)
        self._idempotency.save(idempotency_key, request_hash, payment.reference)

    def find_replay(self, request: PaymentRequest) -> Payment | None:
        """Return the stored payment when this exact request was already made, else None.

        Raises ConflictError when the key was used with a different body.
        """
        return self._find_replay(request.idempotency_key, self._hash_request(request))

    def create_and_pay(self, request: PaymentRequest, *, now: datetime) -> Payment:
        request_hash = self._hash_request(request)
        existing_payment = self._find_replay(request.idempotency_key, request_hash)
        if existing_payment is not None:
            return existing_payment

        service = self._catalog.get_service(request.service_code)
        fee = self._fees.calculate_fee(service.service_id, request.amount, now)
        total = request.amount + fee

        spent_today = self._repository.spent_today(request.customer_id, now)
        recent_attempts = self._repository.recent_attempts(
            request.customer_id, request.velocity_window_seconds, now
        )
        self._repository.record_attempt(request.customer_id, now)

        context = FraudContext(
            customer_id=request.customer_id,
            amount=request.amount,
            total=total,
            is_blocked=request.is_blocked,
            min_payment=request.min_payment,
            max_payment=request.max_payment,
            daily_limit=request.daily_limit,
            spent_today=spent_today,
            recent_attempts=recent_attempts,
            max_payments=request.max_payments,
        )

        payment = Payment(
            reference=request.payment_reference,
            customer_id=request.customer_id,
            amount=request.amount,
            fee=fee,
        )
        try:
            self._claim(payment, request.idempotency_key, request_hash)
        except DuplicatePaymentError:
            # Another request with the same key won the race: return its result.
            winner = self._find_replay(request.idempotency_key, request_hash)
            if winner is None:
                raise ConflictError(
                    f"Payment reference '{request.payment_reference}' is already used "
                    "by another request"
                ) from None
            return winner

        rejection_reason: RejectionReason | None = self._fraud_chain.evaluate(context)
        if rejection_reason is not None:
            if (
                rejection_reason == RejectionReason.VELOCITY_EXCEEDED
                and self._account_block is not None
            ):
                self._account_block.block_account(
                    request.customer_id,
                    rejection_reason.value,
                    now + timedelta(minutes=request.velocity_block_minutes),
                )
            payment.move_to(PaymentState.REJECTED, rejection_reason.value)
            self._repository.save(payment)
            self._publish_status(payment)
            return payment

        try:
            self._wallet.hold_funds(request.customer_id, payment.reference, total)
        except InsufficientFundsError:
            payment.move_to(PaymentState.REJECTED, RejectionReason.INSUFFICIENT_FUNDS.value)
            self._repository.save(payment)
            self._publish_status(payment)
            return payment

        payment.move_to(PaymentState.FUNDS_HELD, "Funds reserved in wallet")
        self._repository.save(payment)

        payment.move_to(PaymentState.SENT_TO_BILLER, "Dispatching payment to biller")
        self._repository.save(payment)

        biller_response: BillerResponse = self._biller.pay(
            BillerRequest(
                payment_reference=payment.reference,
                input_values=request.input_values,
                amount=request.amount,
            )
        )

        if biller_response.result == BillerResult.CONFIRMED:
            self._wallet.capture_hold(payment.reference)
            self._wallet.credit_fee_income(payment.reference, fee)
            commission = self._fees.calculate_commission(fee)
            if request.agent_id is not None and commission > Decimal("0"):
                self._wallet.transfer_commission(payment.reference, request.agent_id, commission)
            payment.move_to(
                PaymentState.COMPLETED,
                biller_response.biller_txn_id or BillerResult.CONFIRMED.value,
            )
        elif biller_response.result == BillerResult.ACCEPTED:
            pass  # Stay in SentToBiller with funds held until biller callback
        elif biller_response.result == BillerResult.REFUSED:
            reason = biller_response.failure_reason or biller_response.result.value
            self._wallet.release_hold(payment.reference, reason)
            payment.move_to(PaymentState.FAILED, reason)
            payment.move_to(PaymentState.REFUNDED, reason)
        else:
            payment.move_to(PaymentState.UNKNOWN, BillerResult.NO_ANSWER.value)

        self._repository.save(payment)
        self._publish_status(payment)
        return payment

    def apply_biller_result(
        self,
        payment_reference: str,
        response: BillerResponse,
        *,
        agent_id: int | None = None,
    ) -> Payment:
        """Apply a delayed or reconciled biller outcome to an existing payment."""
        payment = self._repository.get_by_reference(payment_reference)
        if payment is None:
            raise KeyError(f"Unknown payment reference: {payment_reference}")

        if payment.state in {
            PaymentState.COMPLETED,
            PaymentState.FAILED,
            PaymentState.REJECTED,
            PaymentState.REFUNDED,
        }:
            return payment

        if response.result == BillerResult.CONFIRMED:
            self._wallet.capture_hold(payment.reference)
            self._wallet.credit_fee_income(payment.reference, payment.fee)
            commission = self._fees.calculate_commission(payment.fee)
            if agent_id is not None and commission > Decimal("0"):
                self._wallet.transfer_commission(payment.reference, agent_id, commission)
            payment.move_to(
                PaymentState.COMPLETED,
                response.biller_txn_id or BillerResult.CONFIRMED.value,
            )
        elif response.result == BillerResult.ACCEPTED:
            pass  # Stay in SentToBiller with funds held until biller callback
        elif response.result == BillerResult.REFUSED:
            reason = response.failure_reason or response.result.value
            self._wallet.release_hold(payment.reference, reason)
            payment.move_to(PaymentState.FAILED, reason)
            payment.move_to(PaymentState.REFUNDED, reason)
        else:
            return payment

        self._repository.save(payment)
        self._publish_status(payment)
        return payment
