"""Hard Case 4: Two simultaneous payments from the same wallet where balance covers only one.

Required outcome (Student Brief Section 2.7, NFR-2):
- One succeeds, the other is Rejected (InsufficientFundsError).
- The wallet available balance never goes negative.
- Zero double charges; 100% of ledger entries remain audited.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from sqlalchemy import create_engine, event

from app.core.database import Base, create_session_factory
from app.core.errors import InsufficientFundsError
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.audit.service import AuditService


def _create_concurrent_sqlite_engine(db_path: str):
    """Create a file-backed SQLite engine using BEGIN IMMEDIATE to serialize concurrent writers."""
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        isolation_level="AUTOCOMMIT",
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _do_begin(conn):
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def test_hard_case_4_simultaneous_payments_balance_covers_only_one(tmp_path):
    db_file = tmp_path / "hard_case_4.db"
    engine = _create_concurrent_sqlite_engine(str(db_file))
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as setup_session:
        seed_money_config(setup_session)
        accounts = AccountsService(setup_session)
        wallets = WalletService(setup_session)
        customer = accounts.register_customer(name="Sara Concurrency", phone="01099990001")
        wallets.top_up(
            account_id=customer.id,
            amount=Decimal("400.00"),
            method=TopUpMethod.SIMULATED_CARD,
        )
        setup_session.commit()
        customer_id = customer.id

    barrier = threading.Barrier(2)

    def attempt_hold(payment_reference: str) -> str:
        barrier.wait()
        with session_factory() as session:
            wallets = WalletService(session)
            try:
                wallets.hold_funds(customer_id, payment_reference, Decimal("352.50"))
                session.commit()
                return "HELD"
            except InsufficientFundsError:
                session.rollback()
                return "REJECTED_INSUFFICIENT_FUNDS"

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(attempt_hold, "PAY-2026-CONC-1")
        future_b = pool.submit(attempt_hold, "PAY-2026-CONC-2")
        outcomes = [future_a.result(), future_b.result()]

    assert sorted(outcomes) == ["HELD", "REJECTED_INSUFFICIENT_FUNDS"]

    with session_factory() as verify_session:
        wallets = WalletService(verify_session)
        audit = AuditService(verify_session)
        bal = wallets.get_balance(customer_id)
        assert bal.available == Decimal("47.50")
        assert bal.available >= Decimal("0.00")
        assert bal.held == Decimal("352.50")
        assert audit.verify_money_movement_audit().compliant is True

    engine.dispose()
