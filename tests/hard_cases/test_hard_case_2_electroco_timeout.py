"""Hard Case 2: ElectroCo takes 12 seconds to answer.

Required outcome (Student Brief section 2.7): the payment becomes Unknown, the customer is
told it is being processed, and the money stays held. A payment in Unknown is never refunded
automatically (section 2.5).

The real ElectroCo adapter is used with an httpx transport that behaves like a 12-second
answer: it checks the adapter asked for the 10-second timeout, then raises ReadTimeout, which
is what httpx does when the answer is later than the timeout. The wallet is the real
ledger-backed WalletService, so "money stays held" is checked on the balances.
"""

from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import Hold, HoldStatus, TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.billers.adapters.electroco import ElectroCoAdapter
from app.modules.billers.types import BillerResponse, BillerResult
from app.modules.payments.api import get_payment_service
from app.modules.payments.domain.payment import PaymentState
from app.modules.payments.service import PaymentRequest
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees

BILLER_TIMEOUT_SECONDS = 10.0
ELECTROCO_ANSWER_SECONDS = 12.0
STARTING_BALANCE = Decimal("500.00")
TOTAL = Decimal("352.50")  # 350.00 bill + 2.50 fee
REFERENCE = "PAY-2026-HC2-0001"


class _RecordingEvents:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        self.events.append((event_name, payload))


def _slow_electroco(request: httpx.Request) -> httpx.Response:
    read_timeout = request.extensions["timeout"]["read"]
    assert read_timeout == BILLER_TIMEOUT_SECONDS
    assert ELECTROCO_ANSWER_SECONDS > read_timeout
    raise httpx.ReadTimeout("ElectroCo answered after 12 seconds", request=request)


def _electroco_adapter() -> ElectroCoAdapter:
    base_url = "http://electroco.test"
    client = httpx.Client(base_url=base_url, transport=httpx.MockTransport(_slow_electroco))
    return ElectroCoAdapter(
        base_url=base_url, timeout_seconds=BILLER_TIMEOUT_SECONDS, client=client
    )


@pytest.fixture()
def session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = create_session_factory(engine)()
    seed_money_config(db)
    db.commit()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture()
def customer_id(session) -> int:
    account = AccountsService(session).register_customer(name="Sara", phone="01012345678")
    WalletService(session).top_up(
        account_id=account.id, amount=STARTING_BALANCE, method=TopUpMethod.SIMULATED_CARD
    )
    session.commit()
    return account.id


def _pay_through_slow_electroco(session, customer_id: int, events: _RecordingEvents):
    catalog = FakeCatalog()
    catalog.add_service("ELECTROCO", 1)
    service = get_payment_service(
        session,
        fees=FakeFees(),
        catalog=catalog,
        biller=_electroco_adapter(),
        notifications=events,
    )
    payment = service.create_and_pay(
        PaymentRequest(
            idempotency_key="hc2-key",
            payment_reference=REFERENCE,
            customer_id=customer_id,
            service_code="ELECTROCO",
            input_values={"meter_number": "000000012"},
            amount=Decimal("350.00"),
        ),
        now=datetime.now(timezone.utc),
    )
    session.commit()
    return service, payment


def _hold_status(session) -> str:
    return session.scalar(select(Hold.status).where(Hold.payment_reference == REFERENCE))


def test_hard_case_2_timeout_makes_payment_unknown_and_money_stays_held(session, customer_id):
    events = _RecordingEvents()

    _, payment = _pay_through_slow_electroco(session, customer_id, events)
    balance = WalletService(session).get_balance(customer_id)

    assert payment.state == PaymentState.UNKNOWN
    assert payment.history[-1].from_state == PaymentState.SENT_TO_BILLER
    assert payment.history[-1].to_state == PaymentState.UNKNOWN
    # The money stays held: not spent, not returned.
    assert balance.available == STARTING_BALANCE - TOTAL
    assert balance.held == TOTAL
    assert _hold_status(session) == HoldStatus.ACTIVE.value
    # The customer is told the payment is being processed.
    assert [name for name, _ in events.events] == ["PAYMENT_PROCESSING"]
    assert events.events[0][1]["state"] == "Unknown"


def test_hard_case_2_unknown_is_never_refunded_by_a_later_no_answer(session, customer_id):
    service, _ = _pay_through_slow_electroco(session, customer_id, _RecordingEvents())

    # A retry that still gets no answer must not release the hold.
    still_unknown = service.apply_biller_result(
        REFERENCE, BillerResponse(result=BillerResult.NO_ANSWER)
    )
    session.commit()

    balance = WalletService(session).get_balance(customer_id)
    assert still_unknown.state == PaymentState.UNKNOWN
    assert balance.held == TOTAL
    assert balance.available == STARTING_BALANCE - TOTAL
    assert _hold_status(session) == HoldStatus.ACTIVE.value


def test_hard_case_2_late_confirmation_turns_the_hold_into_a_charge(session, customer_id):
    service, _ = _pay_through_slow_electroco(session, customer_id, _RecordingEvents())

    completed = service.apply_biller_result(
        REFERENCE,
        BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="EC-20261218-00012"),
    )
    session.commit()

    balance = WalletService(session).get_balance(customer_id)
    assert completed.state == PaymentState.COMPLETED
    assert balance.held == Decimal("0.00")
    assert balance.available == STARTING_BALANCE - TOTAL
    assert _hold_status(session) == HoldStatus.CAPTURED.value
