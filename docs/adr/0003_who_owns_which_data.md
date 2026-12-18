# ADR-3: Who owns which data

- **Status:** Accepted
- **Date:** 2026-12-18
- **Owner:** Person C (Abdelrahman)

## Context

PayLink is a modular monolith backed by a single PostgreSQL 16 database (ADR-1), with 31 tables created across Alembic migrations `0001_money_core.py` (14 tables) and `0002_catalog_payments_billers_edges.py` (17 tables). Eight domain modules share this database: Accounts & Wallet, Fees & Commissions, Audit, Payments, Catalog, Biller Integration, Notifications, and Reconciliation.

Without explicit data ownership rules, any module could write directly to another module's tables (for example, Reconciliation updating `payment.state` with raw SQL and bypassing wallet hold capture/release), causing silent money bugs, broken invariants, and tight coupling that prevents splitting modules later.

## Options

| | A. Shared schema, free read/write access | B. Shared database, strict per-module table ownership | C. Separate database per module |
|---|---|---|---|
| Money consistency | One transaction, but any module can corrupt wallet/ledger state. | One ACID transaction covers hold, capture, fee, and audit; only owning module writes its tables. | Requires sagas or 2PC across services; high risk of stuck holds. |
| Delivery effort for 4 students | Lowest, but high merge-conflict and bug risk. | Low: one Postgres instance, one Alembic migration chain, enforced by code review and ports. | High: 8 databases, separate migrations, cross-DB reporting overhead. |
| Safety against bypassing rules | Poor (e.g., raw SQL bypassing `PaymentService.apply_biller_result`). | Strong: cross-module writes must go through the owner's Python `Protocol` port/service. | Enforced by the network/DB boundary. |
| Later split | Very hard. | Straightforward: tables are already logically partitioned by module. | Already split. |

## Decision

**Option B: One PostgreSQL database with strict per-module write ownership.**

Every table has exactly one owning module. Only the owning module may `INSERT`, `UPDATE`, or `DELETE` rows in its tables. Other modules must call the owner's port or service interface (ADR-2).

| Owning Module | Owned Tables / Models | Key Invariants & Notes |
|---|---|---|
| **Accounts & Wallet** (`app/modules/accounts/`) | `Account`, `StaffUser`, `Wallet`, `LedgerEntry` (`ledger_entry`), `Hold` (`hold`), `TopUp`, `LimitPolicy`, `VelocityPolicy` | Append-only ledger; `AVAILABLE` and `HELD` balances are always derived by summing `ledger_entry`, never stored as mutable columns. `hold` carries unique `payment_reference` and nullable `payment_id`. |
| **Fees & Commissions** (`app/modules/fees/`) | `FeeRule`, `FeeTier`, `Promotion`, `CommissionRule`, `Commission` | Single-table `FeeRule` stores `fixed_fee`, `rate`, and `minimum_fee`; tiers stored in `FeeTier`. All money uses exact `DECIMAL(19,2)`. |
| **Audit** (`app/modules/audit/`) | `audit_record` | Immutable audit log linked 1:1 to every `ledger_entry` (`who`, `occurred_at`, `why`, `action`, `target_reference`). |
| **Payments** (`app/modules/payments/`) | `payment`, `payment_state_change`, `idempotency_record`, `bill_inquiry` | Only `PaymentService` transitions `payment.state` (State pattern) and owns `commit()` / `rollback()`. Late biller and reconciliation outcomes enter through `apply_biller_result()`. |
| **Catalog** (`app/modules/catalog/`) | `biller`, `biller_service`, `input_field` | Read by Payments via `CatalogService.get_service` and by Fees via `ServiceLookupPort`. |
| **Biller Integration** (`app/modules/billers/`) | `biller_request`, `retry_attempt`, `biller_callback` | Stores `scheduled_at` and `result` for `Unknown` re-queries. Never mutates `payment` or `wallet` tables directly. |
| **Notifications** (`app/modules/notifications/`) | `notification`, `message_template` | `notification` carries `event_id`, `event`, `payment_reference`, and a unique `(event_id, channel)` constraint for idempotent at-least-once delivery. |
| **Reconciliation** (`app/modules/reconciliation/`) | `settlement_file`, `settlement_record`, `reconciliation_report`, `reconciliation_difference` | Stores `payment_reference`, `reviewed_by`, and difference types (`FAILED_BUT_IN_FILE`, `COMPLETED_BUT_MISSING`, `NOT_FOUND_IN_PAYLINK`, `AMOUNT_MISMATCH`). `SqlPaymentGateway` is strictly read-only. |

### Cross-Module Access Rules

1. **Writes go through ports:** For example, Biller Integration and Reconciliation call `PaymentService.apply_biller_result(payment_reference, response)` rather than updating `payment.state` in SQL.
2. **Reads may be read-only adapters:** Modules like Reconciliation may use a read-only SQL gateway (`SqlPaymentGateway`) when bulk-comparing records without pulling full write models.
3. **Single transaction for money:** Within one payment request, Accounts & Wallet, Fees, and Audit call `flush()` on the shared session while `PaymentService` owns `commit()` and `rollback()`.
4. **Backward-compatible migrations:** Schema changes in Alembic are additive per release (add columns/tables, never drop in the same release) so `scripts/rollback.sh` can revert application images safely.

## Consequences

- **Good:** Preserves ACID guarantees for wallet holds, captures, and double-entry ledger entries without distributed transactions; prevents bugs like raw-SQL updates bypassing wallet holds; keeps future service extraction realistic because table ownership is already clean.
- **Bad:** Because all modules share one PostgreSQL database and schema, write ownership is enforced by convention, ports, and code review rather than separate database users/permissions.
- **Unused for now:** `bill_inquiry` (Payments) and `refund_request` (Accounts & Wallet, for the optional refund requests of FR-27) exist in migration `0002` but no code writes them yet; ownership is fixed so they can be used without another decision.
