"""Hard Case 1: the mobile app sends the same payment twice because the network was slow.

Required outcome (Student Brief section 2.7): one payment, one charge; the second request
returns the first result. These tests use the real SQL repository, idempotency store and
wallet, so "one charge" is checked on the ledger, not on a fake.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import Hold, TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.payments.api import get_payment_service
from app.modules.payments.domain.payment import Payment, PaymentState
from app.modules.payments.models import IdempotencyRecord, PaymentRecord
from app.modules.payments.repository import DuplicatePaymentError
from app.modules.payments.service import PaymentRequest, PaymentService
from app.modules.payments.sql_repository import SqlPaymentRepository
from tests.fakes.fake_biller import FakeBiller
from tests.fakes.fake_catalog import FakeCatalog
from tests.fakes.fake_fees import FakeFees

STARTING_BALANCE = Decimal("1000.00")
TOTAL = Decimal("352.50")  # 350.00 bill + 2.50 fee


class _NoEvents:
    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _request(customer_id: int) -> PaymentRequest:
    return PaymentRequest(
        idempotency_key="app-retry-key-1",
        payment_reference="PAY-2026-HC1-0001",
        customer_id=customer_id,
        service_code="ELECTROCO",
        input_values={"meter_number": "123456789"},
        amount=Decimal("350.00"),
    )


def _service(session: Session, biller: FakeBiller) -> PaymentService:
    catalog = FakeCatalog()
    catalog.add_service("ELECTROCO", 1)
    return get_payment_service(
        session,
        fees=FakeFees(),
        catalog=catalog,
        biller=biller,
        notifications=_NoEvents(),
    )


def _register_customer(session: Session) -> int:
    seed_money_config(session)
    account = AccountsService(session).register_customer(name="Sara", phone="01012345678")
    WalletService(session).top_up(
        account_id=account.id, amount=STARTING_BALANCE, method=TopUpMethod.SIMULATED_CARD
    )
    session.commit()
    return account.id


def _assert_one_payment_one_charge(session: Session, customer_id: int, biller: FakeBiller):
    assert len(biller.requests) == 1
    assert session.scalar(select(func.count()).select_from(PaymentRecord)) == 1
    assert session.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1
    assert session.scalar(select(func.count()).select_from(Hold)) == 1
    balance = WalletService(session).get_balance(customer_id)
    assert balance.available == STARTING_BALANCE - TOTAL
    assert balance.held == Decimal("0.00")


@pytest.fixture()
def factory():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        yield create_session_factory(engine)
    finally:
        engine.dispose()


def test_hard_case_1_same_request_twice_returns_first_result_and_charges_once(factory):
    with factory() as setup:
        customer_id = _register_customer(setup)
    biller = FakeBiller()

    with factory() as first_session:
        first = _service(first_session, biller).create_and_pay(_request(customer_id), now=_now())
        first_session.commit()
    with factory() as second_session:
        second = _service(second_session, biller).create_and_pay(_request(customer_id), now=_now())
        second_session.commit()

    assert first.state == PaymentState.COMPLETED
    assert second.reference == first.reference
    assert second.state == first.state
    assert second.history == first.history
    with factory() as check:
        _assert_one_payment_one_charge(check, customer_id, biller)


def test_hard_case_1_duplicate_that_passed_the_key_lookup_still_pays_once(factory):
    """The race: the duplicate read the key store before the first request saved its key.

    Before the fix, the duplicate went on to hold funds and called the biller a second time.
    Now the payment reference is claimed before any money moves, so it returns the first result.
    """
    with factory() as setup:
        customer_id = _register_customer(setup)
    biller = FakeBiller()

    with factory() as first_session:
        first = _service(first_session, biller).create_and_pay(_request(customer_id), now=_now())
        first_session.commit()

    with factory() as second_session:
        service = _service(second_session, biller)
        real_get = service._idempotency.get
        lookups = {"count": 0}

        def lookup_before_first_request_saved_its_key(key: str, request_hash: str):
            lookups["count"] += 1
            if lookups["count"] == 1:
                return None
            return real_get(key, request_hash)

        service._idempotency.get = lookup_before_first_request_saved_its_key
        second = service.create_and_pay(_request(customer_id), now=_now())
        second_session.commit()

    assert second.reference == first.reference
    assert second.state == PaymentState.COMPLETED
    assert second.history == first.history
    with factory() as check:
        _assert_one_payment_one_charge(check, customer_id, biller)


def test_hard_case_1_reference_insert_conflict_becomes_a_duplicate_error(factory):
    """On Postgres the loser's INSERT waits for the winner, then hits the unique index."""
    with factory() as session:
        repo = SqlPaymentRepository(session)
        repo.create(Payment("PAY-2026-HC1-0002", 1, Decimal("10.00"), Decimal("2.50")))
        session.commit()

        repo._reference_exists = lambda reference: False  # the row was not visible yet
        with pytest.raises(DuplicatePaymentError):
            repo.create(Payment("PAY-2026-HC1-0002", 1, Decimal("10.00"), Decimal("2.50")))

        # The session was rolled back and can still read the winner's row.
        winner = repo.get_by_reference("PAY-2026-HC1-0002")
        assert winner is not None
        assert winner.state == PaymentState.INITIATED


def _serialized_sqlite_engine(db_path: str):
    """File SQLite with BEGIN IMMEDIATE, so two threads really write one after the other."""
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        isolation_level="AUTOCOMMIT",
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def test_hard_case_1_two_identical_requests_at_the_same_moment(tmp_path):
    engine = _serialized_sqlite_engine(str(tmp_path / "hard_case_1.db"))
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with factory() as setup:
        customer_id = _register_customer(setup)
    biller = FakeBiller()
    barrier = threading.Barrier(2)

    def send_payment() -> tuple[str, PaymentState]:
        barrier.wait()
        with factory() as session:
            payment = _service(session, biller).create_and_pay(_request(customer_id), now=_now())
            session.commit()
            return payment.reference, payment.state

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in [pool.submit(send_payment) for _ in range(2)]]

    assert results[0] == results[1] == ("PAY-2026-HC1-0001", PaymentState.COMPLETED)
    with factory() as check:
        _assert_one_payment_one_charge(check, customer_id, biller)
    engine.dispose()
