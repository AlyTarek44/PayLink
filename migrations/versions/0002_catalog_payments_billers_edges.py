"""Catalog, payments, biller integration, refunds, notifications and reconciliation.

Adds the remaining 17 tables (31 in total with revision 0001), the three foreign keys that
revision 0001 left open, two partial unique indexes and the payment reference sequence.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)
MONEY = sa.Numeric(19, 2)
ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _pk() -> sa.Column:
    return sa.Column("id", ID, primary_key=True, autoincrement=True)


def _fk(column: str, target: str, name: str, nullable: bool = False) -> tuple:
    """Return a column and its foreign key constraint."""
    return (
        sa.Column(column, ID, nullable=nullable),
        sa.ForeignKeyConstraint([column], [target], name=name),
    )


def upgrade() -> None:
    # --- Biller Catalog ---------------------------------------------------------------
    op.create_table(
        "biller",
        _pk(),
        sa.Column("code", sa.String(30), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.UniqueConstraint("code", name="uq_biller_code"),
    )
    col, fk = _fk("biller_id", "biller.id", "fk_biller_service_biller")
    op.create_table(
        "biller_service",
        _pk(),
        col,
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("min_amount", MONEY, nullable=False),
        sa.Column("max_amount", MONEY, nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        fk,
        sa.UniqueConstraint("biller_id", "name", name="uq_biller_service_name"),
    )
    col, fk = _fk("service_id", "biller_service.id", "fk_input_field_service")
    op.create_table(
        "input_field",
        _pk(),
        col,
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("field_type", sa.String(30), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        fk,
        sa.UniqueConstraint("service_id", "name", name="uq_input_field_name"),
    )

    # --- Payment Processing -----------------------------------------------------------
    c1, f1 = _fk("customer_id", "account.id", "fk_bill_inquiry_customer")
    c2, f2 = _fk("service_id", "biller_service.id", "fk_bill_inquiry_service")
    op.create_table(
        "bill_inquiry",
        _pk(),
        c1,
        c2,
        sa.Column("input_values", JSON, nullable=False),
        sa.Column("amount_due", MONEY, nullable=False),
        sa.Column("fee", MONEY, nullable=False),
        sa.Column("total", MONEY, nullable=False),
        sa.Column("inquired_at", TS, nullable=False),
        f1,
        f2,
    )
    op.create_index("ix_bill_inquiry_customer_id", "bill_inquiry", ["customer_id"])

    c1, f1 = _fk("customer_id", "account.id", "fk_payment_customer")
    c2, f2 = _fk("agent_id", "account.id", "fk_payment_agent", nullable=True)
    c3, f3 = _fk("service_id", "biller_service.id", "fk_payment_service")
    c4, f4 = _fk("inquiry_id", "bill_inquiry.id", "fk_payment_inquiry", nullable=True)
    op.create_table(
        "payment",
        _pk(),
        sa.Column("reference", sa.String(64), nullable=False),
        c1,
        c2,
        c3,
        c4,
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("fee", MONEY, nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("rejection_reason", sa.String(30), nullable=True),
        sa.Column("failure_reason", sa.String(255), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        f1,
        f2,
        f3,
        f4,
        sa.UniqueConstraint("reference", name="uq_payment_reference"),
        sa.UniqueConstraint("inquiry_id", name="uq_payment_inquiry_id"),
    )
    op.create_index("ix_payment_customer_created", "payment", ["customer_id", "created_at"])
    op.create_index("ix_payment_state", "payment", ["state"])

    col, fk = _fk("payment_id", "payment.id", "fk_state_change_payment")
    op.create_table(
        "payment_state_change",
        _pk(),
        col,
        sa.Column("from_state", sa.String(30), nullable=True),
        sa.Column("to_state", sa.String(30), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("changed_at", TS, nullable=False),
        fk,
    )
    op.create_index("ix_payment_state_change_payment_id", "payment_state_change", ["payment_id"])

    col, fk = _fk("payment_id", "payment.id", "fk_idempotency_payment")
    op.create_table(
        "idempotency_record",
        _pk(),
        col,
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.CHAR(64), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        fk,
        sa.UniqueConstraint("payment_id", name="uq_idempotency_payment_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_idempotency_key"),
    )

    # --- Biller Integration -----------------------------------------------------------
    col, fk = _fk("payment_id", "payment.id", "fk_biller_request_payment")
    op.create_table(
        "biller_request",
        _pk(),
        col,
        sa.Column("reference", sa.String(64), nullable=False),
        sa.Column("sent_at", TS, nullable=False),
        sa.Column("result", sa.String(30), nullable=True),
        sa.Column("error_code", sa.String(30), nullable=True),
        fk,
        sa.UniqueConstraint("payment_id", name="uq_biller_request_payment_id"),
        sa.UniqueConstraint("reference", name="uq_biller_request_reference"),
    )
    col, fk = _fk("biller_request_id", "biller_request.id", "fk_retry_attempt_request")
    op.create_table(
        "retry_attempt",
        _pk(),
        col,
        sa.Column("attempt_number", sa.SmallInteger(), nullable=False),
        sa.Column("scheduled_at", TS, nullable=False),
        sa.Column("result", sa.String(30), nullable=True),
        fk,
        sa.UniqueConstraint("biller_request_id", "attempt_number", name="uq_retry_attempt_number"),
        sa.CheckConstraint("attempt_number BETWEEN 1 AND 3", name="ck_retry_attempt_number"),
    )
    col, fk = _fk("biller_request_id", "biller_request.id", "fk_callback_request")
    op.create_table(
        "biller_callback",
        _pk(),
        col,
        sa.Column("result", sa.String(30), nullable=False),
        sa.Column("received_at", TS, nullable=False),
        sa.Column("is_duplicate", sa.Boolean(), nullable=False, server_default=sa.false()),
        fk,
    )
    # Hard case 6: only one accepted (non-duplicate) callback per biller request.
    op.create_index(
        "uq_biller_callback_first",
        "biller_callback",
        ["biller_request_id"],
        unique=True,
        postgresql_where=sa.text("is_duplicate = false"),
        sqlite_where=sa.text("is_duplicate = 0"),
    )

    # --- Accounts and Wallet: refunds -------------------------------------------------
    c1, f1 = _fk("payment_id", "payment.id", "fk_refund_payment")
    c2, f2 = _fk("customer_id", "account.id", "fk_refund_customer")
    c3, f3 = _fk("reviewed_by", "staff_user.id", "fk_refund_reviewer", nullable=True)
    op.create_table(
        "refund_request",
        _pk(),
        c1,
        c2,
        c3,
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("requested_at", TS, nullable=False),
        f1,
        f2,
        f3,
    )
    # A payment has at most one open or approved refund request (declined ones do not count).
    op.create_index(
        "uq_refund_request_open",
        "refund_request",
        ["payment_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('REQUESTED', 'APPROVED')"),
        sqlite_where=sa.text("status IN ('REQUESTED', 'APPROVED')"),
    )

    # --- Notifications ----------------------------------------------------------------
    op.create_table(
        "message_template",
        _pk(),
        sa.Column("event", sa.String(30), nullable=False),
        sa.Column("channel", sa.String(30), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.UniqueConstraint("event", "channel", name="uq_message_template_event_channel"),
    )
    c1, f1 = _fk("account_id", "account.id", "fk_notification_account")
    # payment_id and template_id are nullable: Notifications consumes events that carry only
    # payment_reference, so it must not depend on the payment row to store a message.
    c2, f2 = _fk("payment_id", "payment.id", "fk_notification_payment", nullable=True)
    c3, f3 = _fk("template_id", "message_template.id", "fk_notification_template", nullable=True)
    op.create_table(
        "notification",
        _pk(),
        c1,
        c2,
        c3,
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("event", sa.String(30), nullable=False),
        sa.Column("payment_reference", sa.String(64), nullable=False),
        sa.Column("channel", sa.String(30), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("retry_count", sa.SmallInteger(), nullable=False, server_default="0"),
        f1,
        f2,
        f3,
        # A consumer sees an event at most once per channel (events are deduplicated by id).
        sa.UniqueConstraint("event_id", "channel", name="uq_notification_event_channel"),
    )
    op.create_index("ix_notification_status", "notification", ["status"])

    # --- Reconciliation ---------------------------------------------------------------
    col, fk = _fk("biller_id", "biller.id", "fk_settlement_file_biller")
    op.create_table(
        "settlement_file",
        _pk(),
        col,
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("received_at", TS, nullable=False),
        fk,
        sa.UniqueConstraint("biller_id", "business_date", name="uq_settlement_file_day"),
    )
    col, fk = _fk("settlement_file_id", "settlement_file.id", "fk_settlement_record_file")
    op.create_table(
        "settlement_record",
        _pk(),
        col,
        sa.Column("reference", sa.String(64), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        fk,
        sa.UniqueConstraint("settlement_file_id", "reference", name="uq_settlement_record_ref"),
    )
    col, fk = _fk("settlement_file_id", "settlement_file.id", "fk_report_file")
    op.create_table(
        "reconciliation_report",
        _pk(),
        col,
        sa.Column("generated_at", TS, nullable=False),
        fk,
        sa.UniqueConstraint("settlement_file_id", name="uq_report_settlement_file_id"),
    )
    c1, f1 = _fk("report_id", "reconciliation_report.id", "fk_difference_report")
    c2, f2 = _fk("payment_id", "payment.id", "fk_difference_payment", nullable=True)
    c3, f3 = _fk("settlement_record_id", "settlement_record.id", "fk_difference_record", True)
    op.create_table(
        "reconciliation_difference",
        _pk(),
        c1,
        c2,
        c3,
        # The reference is always known (from PayLink's payment or from the settlement row);
        # payment_id is filled only when the payment row was resolved.
        sa.Column("payment_reference", sa.String(64), nullable=False),
        sa.Column("difference_type", sa.String(30), nullable=False),
        sa.Column("reviewed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reviewed_by", sa.String(255), nullable=True),
        f1,
        f2,
        f3,
    )

    # --- Foreign keys that revision 0001 could not create yet -------------------------
    with op.batch_alter_table("hold") as batch:
        batch.create_foreign_key("fk_hold_payment", "payment", ["payment_id"], ["id"])
    with op.batch_alter_table("commission") as batch:
        batch.create_foreign_key("fk_commission_payment", "payment", ["payment_id"], ["id"])
    with op.batch_alter_table("promotion") as batch:
        batch.create_foreign_key("fk_promotion_biller", "biller", ["biller_id"], ["id"])

    if op.get_bind().dialect.name == "postgresql":
        # Payment references look like PAY-2026-000001 (see docs/contracts/payments.md).
        op.execute("CREATE SEQUENCE payment_reference_seq START 1")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP SEQUENCE IF EXISTS payment_reference_seq")
    with op.batch_alter_table("promotion") as batch:
        batch.drop_constraint("fk_promotion_biller", type_="foreignkey")
    with op.batch_alter_table("commission") as batch:
        batch.drop_constraint("fk_commission_payment", type_="foreignkey")
    with op.batch_alter_table("hold") as batch:
        batch.drop_constraint("fk_hold_payment", type_="foreignkey")
    for table in (
        "reconciliation_difference",
        "reconciliation_report",
        "settlement_record",
        "settlement_file",
        "notification",
        "message_template",
        "refund_request",
        "biller_callback",
        "retry_attempt",
        "biller_request",
        "idempotency_record",
        "payment_state_change",
        "payment",
        "bill_inquiry",
        "input_field",
        "biller_service",
        "biller",
    ):
        op.drop_table(table)
