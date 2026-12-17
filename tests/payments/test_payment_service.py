from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.core.errors import ConflictError
from app.modules.billers.types import BillerResponse, BillerResult
from app.modules.fraud.chain import FraudChain, default_fraud_chain
from app.modules.payments.domain.payment import PaymentState
from app.modules.payments.idempotency import InMemoryIdempotencyStore
from app.modules.payments.repository import InMemoryPaymentRepository
from app.modules.payments.service import PaymentRequest, PaymentService
from app.modules.payments.types import BillerService, RejectionReason
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_wallet import FakeWallet


class _FakeCatalog:
    def get_service(self, service_code: str) -> BillerService:
        return BillerService(service_id=1, service_code=service_code)


class _FakeFees:
    def calculate_fee(self, service_id: int, amount: Decimal, at: datetime) -> Decimal:
        return Decimal("5.00")

    def calculate_commission(self, fee: Decimal) -> Decimal:
        return Decimal("1.00")


class _RecordingNotifications:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        self.events.append((event_name, payload))


def _make_service(
    *,
    fraud_chain: FraudChain | None = None,
    notifications: _RecordingNotifications | None = None,
) -> tuple[PaymentService, FakeWallet, FakeBiller]:
    repo = InMemoryPaymentRepository()
    idem = InMemoryIdempotencyStore()
    fraud = fraud_chain if fraud_chain is not None else FraudChain(rules=[])
    wallet = FakeWallet()
    fees = _FakeFees()
    catalog = _FakeCatalog()
    biller = FakeBiller()
    svc = PaymentService(
        repository=repo,
        idempotency_store=idem,
        fraud_chain=fraud,
        wallet=wallet,
        fees=fees,
        catalog=catalog,
        biller=biller,
        notifications=notifications,
    )
    return svc, wallet, biller


def _request(
    *,
    key: str = "idem-1",
    ref: str = "PAY-100",
    amount: Decimal = Decimal("100.00"),
    is_blocked: bool = False,
    agent_id: int | None = None,
) -> PaymentRequest:
    return PaymentRequest(
        idempotency_key=key,
        payment_reference=ref,
        customer_id=10,
        service_code="AQUA_CO",
        input_values={"customer_number": "ACC-99"},
        amount=amount,
        is_blocked=is_blocked,
        agent_id=agent_id,
    )


def test_duplicate_request_with_same_key_is_idempotent():
    svc, wallet, biller = _make_service()
    wallet.set_balance(customer_id=10, amount=Decimal("500.00"))
    biller.will_return(BillerResult.CONFIRMED, biller_txn_id="TXN-123")
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    req = _request(agent_id=77)

    first = svc.create_and_pay(req, now=now)
    second = svc.create_and_pay(req, now=now)

    assert first.state == PaymentState.COMPLETED
    assert second.reference == first.reference
    assert len(biller.requests) == 1


def test_same_key_with_different_payload_raises_conflict():
    svc, wallet, biller = _make_service()
    wallet.set_balance(customer_id=10, amount=Decimal("500.00"))
    biller.will_return(BillerResult.CONFIRMED, biller_txn_id="TXN-123")
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    svc.create_and_pay(_request(key="idem-x", amount=Decimal("100.00")), now=now)
    with pytest.raises(ConflictError):
        svc.create_and_pay(_request(key="idem-x", amount=Decimal("200.00")), now=now)


def test_blocked_account_is_rejected_without_calling_biller():
    events = _RecordingNotifications()
    svc, _, biller = _make_service(fraud_chain=default_fraud_chain(), notifications=events)
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    payment = svc.create_and_pay(_request(is_blocked=True), now=now)

    assert payment.state == PaymentState.REJECTED
    assert payment.history[-1].reason == RejectionReason.ACCOUNT_BLOCKED.value
    assert len(biller.requests) == 0
    assert len(events.events) == 1


def test_insufficient_funds_rejects_payment():
    svc, wallet, biller = _make_service()
    wallet.set_balance(customer_id=10, amount=Decimal("20.00"))
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    payment = svc.create_and_pay(_request(amount=Decimal("100.00")), now=now)

    assert payment.state == PaymentState.REJECTED
    assert payment.history[-1].reason == RejectionReason.INSUFFICIENT_FUNDS.value
    assert len(biller.requests) == 0


def test_biller_refused_releases_hold_and_marks_failed():
    svc, wallet, biller = _make_service()
    wallet.set_balance(customer_id=10, amount=Decimal("500.00"))
    biller.will_return(BillerResult.REFUSED, failure_reason="ACCOUNT_CLOSED")
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    payment = svc.create_and_pay(_request(), now=now)

    assert payment.state == PaymentState.REFUNDED
    assert payment.history[-1].reason == "ACCOUNT_CLOSED"


def test_unknown_outcome_can_be_reconciled_to_completed():
    svc, wallet, biller = _make_service()
    wallet.set_balance(customer_id=10, amount=Decimal("500.00"))
    biller.will_return(BillerResult.NO_ANSWER)
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    payment = svc.create_and_pay(_request(ref="PAY-UNK"), now=now)
    assert payment.state == PaymentState.UNKNOWN

    resolved = svc.apply_biller_result(
        "PAY-UNK",
        BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="TXN-LATE"),
        agent_id=5,
    )
    assert resolved.state == PaymentState.COMPLETED
