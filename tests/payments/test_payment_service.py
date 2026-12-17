from datetime import datetime, timezone
from decimal import Decimal

from app.modules.billers.types import BillerResult
from app.modules.fraud.chain import FraudChain
from app.modules.payments.domain.payment import PaymentState
from app.modules.payments.idempotency import InMemoryIdempotencyStore
from app.modules.payments.repository import InMemoryPaymentRepository
from app.modules.payments.service import PaymentRequest, PaymentService
from app.modules.payments.types import BillerService
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_wallet import FakeWallet


class _FakeCatalog:
    def get_service(self, service_code: str) -> BillerService:
        return BillerService(service_id=1, service_code=service_code)


class _FakeFees:
    def __init__(self) -> None:
        self.credited: list[tuple[str, Decimal]] = []

    def calculate_fee(self, service_id: int, amount: Decimal, at: datetime) -> Decimal:
        return Decimal("5.00")

    def calculate_commission(self, fee: Decimal) -> Decimal:
        return Decimal("1.00")

    def credit_fee_income(self, payment_reference: str, amount: Decimal) -> None:
        self.credited.append((payment_reference, amount))


def _make_service() -> tuple[PaymentService, FakeWallet, FakeBiller]:
    repo = InMemoryPaymentRepository()
    idem = InMemoryIdempotencyStore()
    fraud = FraudChain(rules=[])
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
    )
    return svc, wallet, biller


def test_duplicate_request_with_same_key_is_idempotent():
    svc, wallet, biller = _make_service()
    wallet.set_balance(customer_id=10, amount=Decimal("500.00"))
    biller.will_return(BillerResult.CONFIRMED, biller_txn_id="TXN-123")
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    req = PaymentRequest(
        idempotency_key="idem-1",
        payment_reference="PAY-100",
        customer_id=10,
        service_code="AQUA_CO",
        input_values={"customer_number": "ACC-99"},
        amount=Decimal("100.00"),
    )

    first = svc.create_and_pay(req, now=now)
    second = svc.create_and_pay(req, now=now)

    assert first.state == PaymentState.COMPLETED
    assert second.reference == first.reference
    assert len(biller.requests) == 1
