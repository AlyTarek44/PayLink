"""Tests for Accounts, Wallet, Ledger, Holds, Agent Commissions, Seed, and Audit (NFR-5)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.errors import ConflictError, InsufficientFundsError, ValidationError
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod, VerificationLevel
from app.modules.accounts.wallet_service import WalletService
from app.modules.audit.service import AuditService


@pytest.fixture()
def db_session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = create_session_factory(engine)()
    seed_money_config(session)
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_seed_money_config_is_idempotent(db_session):
    seed_money_config(db_session)
    db_session.commit()

    accounts = AccountsService(db_session)
    basic = accounts.get_limit_policy("BASIC")
    verified = accounts.get_limit_policy("VERIFIED")
    velocity = accounts.get_velocity_policy()

    assert basic.daily_limit == Decimal("5000.00")
    assert basic.min_payment == Decimal("5.00")
    assert basic.max_payment == Decimal("10000.00")
    assert verified.daily_limit == Decimal("30000.00")
    assert velocity.max_payments == 5
    assert velocity.window_seconds == 60
    assert velocity.block_minutes == 10


def test_register_upgrade_and_block_unblock_customer(db_session):
    accounts = AccountsService(db_session)
    customer = accounts.register_customer(name="Sara Ali", phone="01000000001")
    db_session.commit()

    assert customer.verification_level == VerificationLevel.BASIC.value
    assert not accounts.is_blocked(customer.id)

    with pytest.raises(ConflictError):
        accounts.register_customer(name="Duplicate", phone="01000000001")

    upgraded = accounts.upgrade_to_verified(account_id=customer.id, who="admin:1")
    db_session.commit()
    assert upgraded.verification_level == VerificationLevel.VERIFIED.value

    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    accounts.block_account(customer.id, "Velocity exceeded", now + timedelta(minutes=10))
    db_session.commit()
    assert accounts.is_blocked(customer.id, now=now + timedelta(minutes=5))
    assert not accounts.is_blocked(customer.id, now=now + timedelta(minutes=11))

    accounts.block_account(customer.id, "Suspicious activity", blocked_until=None, who="support:1")
    db_session.commit()
    assert accounts.is_blocked(customer.id, now=now + timedelta(days=365))

    accounts.unblock_account(account_id=customer.id, who="support:1")
    db_session.commit()
    assert not accounts.is_blocked(customer.id)


def test_worked_ledger_example_completed_agent_payment_and_audit(db_session):
    accounts = AccountsService(db_session)
    wallets = WalletService(db_session)
    audit = AuditService(db_session)

    sara = accounts.register_customer(name="Sara", phone="01011111111")
    agent = accounts.register_agent(name="Shop Owner", phone="01022222222", shop_name="Cairo Pay")
    db_session.commit()

    wallets.top_up(account_id=sara.id, amount=Decimal("500.00"), method=TopUpMethod.SIMULATED_CARD)
    db_session.commit()
    bal = wallets.get_balance(sara.id)
    assert bal.available == Decimal("500.00")
    assert bal.held == Decimal("0.00")

    hold = wallets.hold_funds(sara.id, "PAY-2026-000001", Decimal("352.50"))
    db_session.commit()
    assert hold.payment_reference == "PAY-2026-000001"
    assert hold.amount == Decimal("352.50")

    bal = wallets.get_balance(sara.id)
    assert bal.available == Decimal("147.50")
    assert bal.held == Decimal("352.50")

    wallets.capture_hold("PAY-2026-000001")
    wallets.credit_fee_income("PAY-2026-000001", Decimal("2.50"))
    wallets.transfer_commission("PAY-2026-000001", agent.id, Decimal("1.00"))
    db_session.commit()

    sara_bal = wallets.get_balance(sara.id)
    agent_bal = wallets.get_balance(agent.id)
    paylink_wallet = wallets.get_paylink_wallet()
    paylink_bal = wallets.get_balance(paylink_wallet.account_id)

    assert sara_bal.available == Decimal("147.50")
    assert sara_bal.held == Decimal("0.00")
    assert agent_bal.available == Decimal("1.00")
    assert paylink_bal.available == Decimal("1.50")

    # Conservation: Sara (147.50) + PayLink (1.50) + Agent (1.00) + Biller (350.00) = 500.00
    assert sara_bal.available + paylink_bal.available + agent_bal.available + Decimal(
        "350.00"
    ) == Decimal("500.00")

    # Idempotency check
    wallets.capture_hold("PAY-2026-000001")
    wallets.credit_fee_income("PAY-2026-000001", Decimal("2.50"))
    wallets.transfer_commission("PAY-2026-000001", agent.id, Decimal("1.00"))
    db_session.commit()
    assert wallets.get_balance(agent.id).available == Decimal("1.00")
    assert wallets.get_balance(paylink_wallet.account_id).available == Decimal("1.50")

    report = audit.verify_money_movement_audit()
    assert report.compliant is True
    assert report.total_ledger_entries == 7
    assert report.audited_ledger_entries == 7


def test_release_hold_returns_funds_and_is_idempotent(db_session):
    accounts = AccountsService(db_session)
    wallets = WalletService(db_session)

    sara = accounts.register_customer(name="Sara", phone="01033333333")
    agent = accounts.register_agent(name="Agent 1", phone="01044444444", shop_name="Giza Shop")
    wallets.top_up(
        account_id=sara.id,
        amount=Decimal("400.00"),
        method=TopUpMethod.AGENT_CASH,
        agent_id=agent.id,
    )
    wallets.hold_funds(sara.id, "PAY-2026-000002", Decimal("352.50"))
    db_session.commit()

    wallets.release_hold("PAY-2026-000002", "AquaCo refused: AQ_ERR_OVERPAY")
    wallets.release_hold("PAY-2026-000002", "Retry release")
    db_session.commit()

    bal = wallets.get_balance(sara.id)
    assert bal.available == Decimal("400.00")
    assert bal.held == Decimal("0.00")

    history = wallets.get_history(sara.id)
    assert len(history) == 5
    assert history[0].entry_type == "RELEASE"
    assert history[-1].entry_type == "TOP_UP"


def test_hold_rejects_when_balance_insufficient(db_session):
    accounts = AccountsService(db_session)
    wallets = WalletService(db_session)

    sara = accounts.register_customer(name="Sara", phone="01055555555")
    wallets.top_up(account_id=sara.id, amount=Decimal("100.00"), method=TopUpMethod.SIMULATED_CARD)
    db_session.commit()

    with pytest.raises(InsufficientFundsError):
        wallets.hold_funds(sara.id, "PAY-2026-000003", Decimal("150.00"))

    with pytest.raises(ValidationError):
        wallets.top_up(
            account_id=sara.id,
            amount=Decimal("50.00"),
            method=TopUpMethod.AGENT_CASH,
            agent_id=None,
        )
