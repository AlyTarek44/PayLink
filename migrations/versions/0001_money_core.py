"""Money core: accounts, wallet, ledger, holds, top-ups, limits, fees, commissions, audit.

These 14 tables match the ORM models owned by Accounts and Wallet, Fees and Commissions and
Audit. Columns that must point at tables created in revision 0002 (hold.payment_id,
commission.payment_id, promotion.biller_id) are plain integers here and get their foreign
keys in 0002, so each revision can be applied on its own.

Revision ID: 0001
Revises:
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)
MONEY = sa.Numeric(19, 2)
ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _pk() -> sa.Column:
    return sa.Column("id", ID, primary_key=True, autoincrement=True)


def upgrade() -> None:
    op.create_table(
        "account",
        _pk(),
        sa.Column("account_type", sa.String(30), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(20), nullable=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("blocked_until", TS, nullable=True),
        sa.Column("verification_level", sa.String(30), nullable=True),
        sa.Column("shop_name", sa.String(255), nullable=True),
        sa.UniqueConstraint("phone", name="uq_account_phone"),
    )
    op.create_table(
        "staff_user",
        _pk(),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("role", sa.String(30), nullable=False),
    )
    op.create_table(
        "audit_record",
        _pk(),
        sa.Column("staff_user_id", ID, nullable=True),
        sa.Column("who", sa.String(255), nullable=False),
        sa.Column("occurred_at", TS, nullable=False),
        sa.Column("why", sa.String(255), nullable=False),
        sa.Column("action", sa.String(255), nullable=False),
        sa.Column("target_reference", sa.String(255), nullable=False),
        sa.ForeignKeyConstraint(["staff_user_id"], ["staff_user.id"], name="fk_audit_staff_user"),
    )
    op.create_index("ix_audit_record_staff_user_id", "audit_record", ["staff_user_id"])
    op.create_index("ix_audit_record_target_reference", "audit_record", ["target_reference"])

    op.create_table(
        "wallet",
        _pk(),
        sa.Column("account_id", ID, nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["account.id"], name="fk_wallet_account"),
        sa.UniqueConstraint("account_id", name="uq_wallet_account_id"),
    )
    op.create_table(
        "ledger_entry",
        _pk(),
        sa.Column("wallet_id", ID, nullable=False),
        sa.Column("audit_record_id", ID, nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("entry_type", sa.String(30), nullable=False),
        sa.Column("balance_type", sa.String(30), nullable=False),
        sa.Column("reference", sa.String(255), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallet.id"], name="fk_ledger_wallet"),
        sa.ForeignKeyConstraint(["audit_record_id"], ["audit_record.id"], name="fk_ledger_audit"),
        sa.UniqueConstraint("audit_record_id", name="uq_ledger_entry_audit_record_id"),
    )
    op.create_index("ix_ledger_entry_wallet_id", "ledger_entry", ["wallet_id"])
    op.create_index("ix_ledger_entry_reference", "ledger_entry", ["reference"])

    op.create_table(
        "hold",
        _pk(),
        sa.Column("wallet_id", ID, nullable=False),
        sa.Column("payment_reference", sa.String(64), nullable=False),
        # Foreign key to payment.id is added in revision 0002.
        sa.Column("payment_id", ID, nullable=True),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallet.id"], name="fk_hold_wallet"),
        sa.UniqueConstraint("payment_reference", name="uq_hold_payment_reference"),
        sa.UniqueConstraint("payment_id", name="uq_hold_payment_id"),
    )
    op.create_index("ix_hold_wallet_id", "hold", ["wallet_id"])

    op.create_table(
        "top_up",
        _pk(),
        sa.Column("wallet_id", ID, nullable=False),
        sa.Column("agent_id", ID, nullable=True),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("method", sa.String(30), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallet.id"], name="fk_top_up_wallet"),
        sa.ForeignKeyConstraint(["agent_id"], ["account.id"], name="fk_top_up_agent"),
    )
    op.create_index("ix_top_up_wallet_id", "top_up", ["wallet_id"])

    op.create_table(
        "limit_policy",
        _pk(),
        sa.Column("verification_level", sa.String(30), nullable=False),
        sa.Column("daily_limit", MONEY, nullable=False),
        sa.Column("min_payment", MONEY, nullable=False),
        sa.Column("max_payment", MONEY, nullable=False),
        sa.UniqueConstraint("verification_level", name="uq_limit_policy_level"),
    )
    op.create_table(
        "velocity_policy",
        _pk(),
        sa.Column("max_payments", sa.Integer(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("block_minutes", sa.Integer(), nullable=False),
    )

    op.create_table(
        "fee_rule",
        _pk(),
        sa.Column("rule_type", sa.String(30), nullable=False),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("fixed_fee", MONEY, nullable=True),
        sa.Column("rate", sa.Numeric(7, 4), nullable=True),
        sa.Column("minimum_fee", MONEY, nullable=True),
        sa.UniqueConstraint("category", name="uq_fee_rule_category"),
    )
    op.create_table(
        "fee_tier",
        _pk(),
        sa.Column("fee_rule_id", ID, nullable=False),
        sa.Column("up_to_amount", MONEY, nullable=True),
        sa.Column("fee", MONEY, nullable=False),
        sa.ForeignKeyConstraint(["fee_rule_id"], ["fee_rule.id"], name="fk_fee_tier_rule"),
    )
    op.create_table(
        "promotion",
        _pk(),
        # Foreign key to biller.id is added in revision 0002.
        sa.Column("biller_id", ID, nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
    )
    op.create_index("ix_promotion_biller_id", "promotion", ["biller_id"])
    op.create_table(
        "commission_rule",
        _pk(),
        sa.Column("rate", sa.Numeric(7, 4), nullable=False),
    )
    op.create_table(
        "commission",
        _pk(),
        # Foreign key to payment.id is added in revision 0002.
        sa.Column("payment_id", ID, nullable=False),
        sa.Column("agent_id", ID, nullable=False),
        sa.Column("commission_rule_id", ID, nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("credited_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["agent_id"], ["account.id"], name="fk_commission_agent"),
        sa.ForeignKeyConstraint(
            ["commission_rule_id"], ["commission_rule.id"], name="fk_commission_rule"
        ),
        sa.UniqueConstraint("payment_id", name="uq_commission_payment_id"),
    )
    op.create_index("ix_commission_agent_id", "commission", ["agent_id"])


def downgrade() -> None:
    for table in (
        "commission",
        "commission_rule",
        "promotion",
        "fee_tier",
        "fee_rule",
        "velocity_policy",
        "limit_policy",
        "top_up",
        "hold",
        "ledger_entry",
        "wallet",
        "audit_record",
        "staff_user",
        "account",
    ):
        op.drop_table(table)
