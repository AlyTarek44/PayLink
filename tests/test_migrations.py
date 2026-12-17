"""Schema migrations: 31 tables, no drift from the ORM models, and the key constraints."""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.database import Base

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_TABLES = {
    # revision 0001
    "account", "staff_user", "audit_record", "wallet", "ledger_entry", "hold", "top_up",
    "limit_policy", "velocity_policy", "fee_rule", "fee_tier", "promotion",
    "commission_rule", "commission",
    # revision 0002
    "biller", "biller_service", "input_field", "bill_inquiry", "payment",
    "payment_state_change", "idempotency_record", "biller_request", "retry_attempt",
    "biller_callback", "refund_request", "message_template", "notification",
    "settlement_file", "settlement_record", "reconciliation_report",
    "reconciliation_difference",
}  # fmt: skip


def _config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture(params=["sqlite", "postgres"])
def migrated_url(request, tmp_path):
    """A freshly migrated database, on SQLite and (when configured) on PostgreSQL."""
    if request.param == "sqlite":
        url = f"sqlite+pysqlite:///{tmp_path / 'migrated.db'}"
    else:
        url = os.getenv("TEST_DATABASE_URL", "")
        if not url:
            pytest.skip("TEST_DATABASE_URL is not set")
        if "test" not in url.rsplit("/", 1)[-1]:
            pytest.skip(
                "TEST_DATABASE_URL must name a throwaway database (its name contains 'test')"
            )
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
        engine.dispose()
    command.upgrade(_config(url), "head")
    return url


def _tables(url: str) -> set[str]:
    engine = create_engine(url)
    names = set(inspect(engine).get_table_names()) - {"alembic_version"}
    engine.dispose()
    return names


def test_migrations_create_all_31_tables(migrated_url):
    assert _tables(migrated_url) == EXPECTED_TABLES
    assert len(EXPECTED_TABLES) == 31


def test_revision_0001_alone_creates_the_14_money_core_tables(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'first.db'}"
    command.upgrade(_config(url), "0001")
    assert len(_tables(url)) == 14


def test_downgrade_to_base_removes_every_table(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'down.db'}"
    config = _config(url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    assert _tables(url) == set()


def test_models_and_migrations_agree_on_columns(migrated_url):
    """Every ORM table exists in the migrated schema with the same columns and nullability."""
    engine = create_engine(migrated_url)
    inspector = inspect(engine)
    for table in Base.metadata.sorted_tables:
        assert inspector.has_table(table.name), f"{table.name} is not created by a migration"
        migrated = {c["name"]: c for c in inspector.get_columns(table.name)}
        assert set(migrated) == set(table.columns.keys()), table.name
        for column in table.columns:
            assert (
                migrated[column.name]["nullable"] == column.nullable
            ), f"{table.name}.{column.name} nullability differs"
            model_type = column.type.python_type
            assert (
                migrated[column.name]["type"].python_type is model_type
            ), f"{table.name}.{column.name} type differs"
    engine.dispose()


def test_no_float_columns_anywhere(migrated_url):
    """NFR: money is exact. No FLOAT/REAL/DOUBLE column may exist in the schema."""
    engine = create_engine(migrated_url)
    inspector = inspect(engine)
    for table in inspector.get_table_names():
        for column in inspector.get_columns(table):
            name = str(column["type"]).upper()
            assert not any(
                word in name for word in ("FLOAT", "REAL", "DOUBLE")
            ), f"{table}.{column['name']} uses {name}"
    engine.dispose()


def _insert_payment_chain(connection) -> None:
    """Insert the minimum rows needed to test constraints on payment-related tables."""
    connection.execute(text("INSERT INTO account (id, account_type, name, status) "
                            "VALUES (1, 'CUSTOMER', 'Sara', 'ACTIVE')"))  # fmt: skip
    connection.execute(text("INSERT INTO biller (id, code, name, status) "
                            "VALUES (1, 'ELECTROCO', 'ElectroCo', 'ACTIVE')"))  # fmt: skip
    connection.execute(text(
        "INSERT INTO biller_service "
        "(id, biller_id, name, category, min_amount, max_amount, status) "
        "VALUES (1, 1, 'Electricity', 'ELECTRICITY', 5, 10000, 'ACTIVE')"
    ))  # fmt: skip
    connection.execute(text(
        "INSERT INTO payment "
        "(id, reference, customer_id, service_id, amount, fee, state, created_at) "
        "VALUES (1, 'PAY-2026-000001', 1, 1, 350, 2.5, 'Initiated', '2026-12-16 10:00:00')"
    ))  # fmt: skip


def test_only_one_open_or_approved_refund_request_per_payment(migrated_url):
    engine = create_engine(migrated_url)
    insert = text(
        "INSERT INTO refund_request (payment_id, customer_id, reason, status, requested_at) "
        "VALUES (1, 1, 'wrong bill', :status, '2026-12-16 11:00:00')"
    )
    with engine.begin() as connection:
        _insert_payment_chain(connection)
        connection.execute(insert, {"status": "DECLINED"})
        connection.execute(insert, {"status": "DECLINED"})  # declined ones never block
        connection.execute(insert, {"status": "REQUESTED"})
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(insert, {"status": "APPROVED"})
    engine.dispose()


def test_only_one_non_duplicate_callback_per_biller_request(migrated_url):
    """Hard case 6 at the schema level: the second 'success' callback can only be a duplicate."""
    engine = create_engine(migrated_url)
    insert = text(
        "INSERT INTO biller_callback (biller_request_id, result, received_at, is_duplicate) "
        "VALUES (1, 'CONFIRMED', '2026-12-16 11:00:00', :dup)"
    )
    with engine.begin() as connection:
        _insert_payment_chain(connection)
        connection.execute(text(
            "INSERT INTO biller_request (id, payment_id, reference, sent_at) "
            "VALUES (1, 1, 'PAY-2026-000001', '2026-12-16 10:01:00')"
        ))  # fmt: skip
        connection.execute(insert, {"dup": False})
        connection.execute(insert, {"dup": True})
        connection.execute(insert, {"dup": True})
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(insert, {"dup": False})
    engine.dispose()


def test_payment_reference_is_unique(migrated_url):
    engine = create_engine(migrated_url)
    with engine.begin() as connection:
        _insert_payment_chain(connection)
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO payment (id, reference, customer_id, service_id, amount, fee, state, "
            "created_at) VALUES (2, 'PAY-2026-000001', 1, 1, 10, 2.5, 'Initiated', "
            "'2026-12-16 10:00:00')"
        ))  # fmt: skip
    engine.dispose()


def test_reference_sequence_exists_on_postgres(migrated_url):
    if not migrated_url.startswith("postgresql"):
        pytest.skip("PostgreSQL only")
    engine = create_engine(migrated_url)
    with engine.begin() as connection:
        first = connection.execute(text("SELECT nextval('payment_reference_seq')")).scalar_one()
        second = connection.execute(text("SELECT nextval('payment_reference_seq')")).scalar_one()
    assert (first, second) == (1, 2)
    engine.dispose()
