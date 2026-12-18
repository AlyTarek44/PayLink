# Person A cheat sheet: Core, Accounts & Wallet, Fees & Commissions, Audit

**One sentence each**
- Core: shared settings, exact `Decimal` money helpers, SQLAlchemy 2.0 `Base`/`get_db`, domain exceptions (`PayLinkError`), and the idempotent money-config seeder.
- Accounts: customer/agent registration (with wallet), `BASIC -> VERIFIED` upgrade, indefinite or timed block/unblock, and configurable limit/velocity policies; implements `AccountBlockPort`.
- Wallet: append-only, ledger-derived `AVAILABLE` and `HELD` balances (never mutable columns), top-ups, concurrency-safe idempotent holds (`hold`, `capture`, `release`), fee income, and agent commission transfers; implements `WalletPort`.
- Fees & Commissions: Strategy pattern (`FixedFeeStrategy`, `PercentageFeeStrategy`, `TieredFeeStrategy`), inclusive zero-fee biller promotions, and 40% agent commission; implements `FeePort` (wired to `CatalogService.get_descriptor`).
- Audit: immutable `audit_record` (`who`, `occurred_at`, `why`, `action`, `target_reference`) linked 1:1 to every `ledger_entry`, plus the NFR-5 compliance check (`verify_money_movement_audit`).
- Docs owned: `docs/contracts/money-core.md`, `README.md` (2-command start), and `docs/deployment-comparison.md`. (FR-27 completed-payment refunds are optional and not implemented.)

**Where**
| What | Path |
|---|---|
| Settings & Section 2.6 defaults | `app/core/config.py` (`load_app_settings`, `DEFAULT_*`) |
| Exact money helpers | `app/core/money.py` (`to_decimal`, `quantize_egp`, `format_egp`, `ensure_positive`) |
| DB engine, `Base`, `get_db` | `app/core/database.py` (`utc_now`, `create_db_engine`, `reset_database_state`) |
| Shared errors | `app/core/errors.py` (`PayLinkError`, `InsufficientFundsError`, `ValidationError`, `ConflictError`, `*NotFoundError`) |
| Idempotent seeder | `app/core/seed.py` (`seed_money_config`; run by `scripts/bootstrap.py`) |
| Accounts & wallet ORM models | `app/modules/accounts/models.py` (`Account`, `StaffUser`, `Wallet`, `LedgerEntry`, `Hold`, `TopUp`, `LimitPolicy`, `VelocityPolicy`) |
| Accounts service | `app/modules/accounts/accounts_service.py` (`AccountsService`) |
| Wallet & ledger service | `app/modules/accounts/wallet_service.py` (`WalletService`, `WalletBalance`) |
| Fee & commission models | `app/modules/fees/models.py` (`FeeRule`, `FeeTier`, `Promotion`, `CommissionRule`, `Commission`) |
| Strategy pattern | `app/modules/fees/strategies.py` (`FeeStrategy`, `Fixed*`, `Percentage*`, `Tiered*`, `build_strategy_from_rule`) |
| Fee service & lookup port | `app/modules/fees/service.py` (`FeeService`, `ServiceDescriptor`, `ServiceLookupPort`) |
| Audit model & service | `app/modules/audit/models.py`, `app/modules/audit/service.py` (`AuditService`, `AuditCheckReport`) |
| REST APIs (15 routes) | `app/modules/accounts/api.py` (10), `app/modules/fees/api.py` (3), `app/modules/audit/api.py` (2) |
| Router wiring & error handler | `app/main.py` (`handle_paylink_error` returns `{"error", "detail"}`) |
| Contract & worked ledger | `docs/contracts/money-core.md` |
| Deployment comparison | `docs/deployment-comparison.md` (Local Compose vs. Cloud VM vs. Managed Containers) |

**REST endpoints (all under `/api/v1`)**
- Accounts & Wallet: `POST /customers`, `POST /agents`, `POST /customers/{id}/upgrade`, `GET /wallets/{id}/balance`, `GET /wallets/{id}/history`, `POST /wallets/{id}/top-ups`, `POST /accounts/{id}/block`, `POST /accounts/{id}/unblock`, `GET /admin/limits`, `PUT /admin/limits/{level}`.
- Fees (admin): `GET /admin/fees`, `PUT /admin/fees/{category}`, `POST /admin/promotions`.
- Audit: `GET /audit/records`, `GET /audit/verify`.

**Worked ledger (Sara pays 350.00 EGP + 2.50 fee via agent, from 500.00 top-up)**
1. `top_up(500.00)`: Sara `AVAILABLE +500.00` (`TOP_UP`).
2. `hold_funds(352.50)`: Sara `AVAILABLE -352.50`, `HELD +352.50` (`HOLD`). Balance: 147.50 / 352.50.
3. Confirmed: `capture_hold` -> Sara `HELD -352.50` (`CHARGE`); `credit_fee_income` -> PayLink `AVAILABLE +2.50` (`FEE_INCOME`); `transfer_commission` -> PayLink `AVAILABLE -1.00`, Agent `AVAILABLE +1.00` (`COMMISSION`). Check: `147.50 + 1.50 + 1.00 + 350.00 = 500.00`.
4. Refused instead of step 3: `release_hold` -> Sara `HELD -352.50`, `AVAILABLE +352.50` (`RELEASE`). Back to 500.00 / 0.00; no fee or commission.

**Hard cases & TDD evidence**
- 4 (two simultaneous payments, balance covers one): `tests/hard_cases/test_hard_case_4_concurrency.py` (SQLite `test_hard_case_4_simultaneous_payments_balance_covers_only_one` + Postgres `test_hard_case_4_simultaneous_payments_postgres` when `TEST_DATABASE_URL` is set, as in CI). Two threads synchronized with `threading.Barrier(2)` try to hold `352.50` from `400.00`. One gets `HELD`, the other `InsufficientFundsError`; balance is `47.50` available / `352.50` held, never negative. PostgreSQL runs on the Alembic-migrated schema and asserts `SELECT ... FOR UPDATE` is emitted; SQLite ignores it (`_supports_for_update()`), so the local SQLite variant uses WAL + `BEGIN IMMEDIATE`.
- 8 (add a new biller without touching core): `tests/hard_cases/test_hard_case_8_add_biller.py`. Registers `_GasCoAdapter` in `BillerFactory` + upserts `GAS` fee rule (`3.00` fixed) and completes a `120.00 + 3.00` payment; second test scans `accounts/`, `fees/`, `audit/`, `payments/` to assert none hardcode `ELECTROCO`, `AQUACO`, `TOPUPNET`, or `GASCO`.
- TDD commits (Fees Strategy pattern): `d3b11f0` (RED: `tests/test_fees.py`) -> `b0407a3` (GREEN: inline `if/elif` in `FeeService`) -> `61e390a` (REFACTOR: `app/modules/fees/strategies.py`).
- Other tests (23 total across 6 files): `tests/test_core_money.py` (4), `tests/test_fees.py` (8), `tests/test_wallet_and_accounts.py` (5), `tests/test_money_core_api.py` (2), plus HC4 (2) and HC8 (2).

**Numbers & rules to remember**
- Rounding: `Decimal` only, `ROUND_HALF_UP` to `0.01` (`Numeric(19, 2)`, rates `Numeric(7, 4)`). `to_decimal()` raises `TypeError` on `float` and `bool`.
- Limits: `BASIC` `5000.00`/day, `VERIFIED` `30000.00`/day; single payment `5.00`–`10000.00`.
- Velocity default: `5` payments in `60` s -> `10` min block.
- Fees: `ELECTRICITY`/`WATER` fixed `2.50`; `MOBILE_TOP_UP` `1.5%` (`0.0150`), min `1.00`; `INTERNET` tiered `2.00` (`<= 200.00`), `4.00` (`> 200.00`). Promotions are inclusive (`start_date <= on_date <= end_date`) and return `0.00`.
- Commission: `40%` (`0.4000`) of service fee (so `0.00` during a promotion).
- Transaction rule: services call `session.flush()`, **never** `session.commit()`. The caller (API route or `PaymentService`) owns commit/rollback so holds + payment state stay atomic.
- Timezone default: `APP_TIMEZONE=Africa/Cairo`.

**Likely live changes and where to make them**
- "Add a new fee rule type (e.g. capped percentage or percentage + fixed)": add a `FeeStrategy` subclass and a branch in `build_strategy_from_rule` in `app/modules/fees/strategies.py`; if it needs a new column, add it to `FeeRule` in `fees/models.py`, wire `upsert_fee_rule` / `fees/api.py`, and add a test in `tests/test_fees.py`.
- "Change a fee, tier, or limit": update defaults in `app/core/config.py` (for fresh seeds) or call `PUT /api/v1/admin/fees/{category}` / `PUT /api/v1/admin/limits/{level}` at runtime (FR-24, no redeploy).
- "Add a third tier to internet (e.g. > 1000 -> 6.00)": add `TierSpec` / row via `PUT /api/v1/admin/fees/INTERNET` (and `DEFAULT_FEE_RULES` in `config.py`). `TieredFeeStrategy` auto-sorts bounded tiers ascending and puts `None` last.
- "Add a minimum or maximum top-up amount": validate in `WalletService.top_up` (`app/modules/accounts/wallet_service.py`) and raise `ValidationError`.
- "Block top-ups or holds for blocked accounts": call `AccountsService(self._session).is_blocked(...)` and raise `AccountBlockedError` (already defined in `app/core/errors.py`, HTTP 422).
- "Require a non-zero `0.00` audit or check a new admin action": call `self._audit.record(who=..., why=..., action=..., target_reference=...)` in the service or API before `commit()`.
- "Add a new verification level (e.g. `VIP`)": add enum value to `VerificationLevel` in `accounts/models.py`, seed a `LimitPolicy` in `config.py`, and update `AccountsService` upgrade logic.

**Why these choices (and subtle gotchas to know in Q&A)**
- Ledger-derived balances instead of a `balance` column prevent lost updates and make every change auditable by construction (FR-5, NFR-5).
- `hold` has a unique `payment_reference` alongside nullable `payment_id` so `WalletPort` stays decoupled from Person B's `payment` table.
- Idempotency on every write: `hold_funds`, `capture_hold`, `release_hold` key on `payment_reference` (and check hold status); `credit_fee_income` and `transfer_commission` check for an existing `(wallet_id, reference, entry_type)` row.
- Gotchas: `FeeService.upsert_fee_rule` and `create_promotion` do not write audit rows themselves (`fees/api.py` does), whereas `AccountsService` writes them inside the service. `AccountsService.is_blocked` returns `False` after `blocked_until` expires without flipping `status` back to `ACTIVE`. `transfer_commission` assumes `credit_fee_income` already ran and does not check PayLink's balance. The `Commission` ORM model exists in `fees/models.py`, while `transfer_commission` records `LedgerEntry` rows.
- Scope decisions (`docs/contracts/money-core.md` §6, `docs/requirements.md` §5): Section 2.5 wins over FR-27 (`Completed` is strictly final; FR-27 is `Could` / out of scope for Phase 2 and would be a separate compensating `REFUND` entry if added later). Auth on admin/support endpoints (block/unblock, upgrade, fees, limits) is also out of scope for Phase 2 (not required by the brief; `ADMIN`/`SUPPORT` roles are seeded and all calls are audited).
