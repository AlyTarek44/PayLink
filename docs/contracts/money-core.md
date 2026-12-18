# Money Core Contract (Accounts & Wallet, Fees & Commissions, Audit), v1.0

**Owner:** Person A (Omar — Money Core)  
**Consumers:** Payment Processing (Person B), Biller Integration (Person C), Catalog / Notifications / Reconciliation (Person D), REST API  
**Status:** v1.0 — aligns with `docs/contracts/payments.md` v1.0 and `app/modules/payments/ports.py` without altering any port signatures.

---

## 1. Scope and Ownership

Person A owns:
1. **`app/core/`**: Shared configuration, exact `Decimal` money helpers, SQLAlchemy `Base` and session/unit-of-work factory, and shared domain exceptions.
2. **Accounts and Wallet (`app/modules/accounts/`)**: Customers, agents, PayLink system account, staff users, wallets, ledger entries, holds, top-ups, account blocking/unblocking, and limit/velocity policy configuration.
3. **Fees and Commissions (`app/modules/fees/`)**: Fee rules (Strategy pattern: fixed, percentage, tiered), promotions, and agent commission calculation (40% default).
4. **Audit (`app/modules/audit/`)**: Immutable `audit_record` creation for every money movement and admin/support action, plus the NFR-5 audit verification check.

---

## 2. Sign-Off on Person B's Proposed Ports (`app/modules/payments/ports.py`)

All signatures proposed by Person B are **accepted as-is** with zero breaking changes:

| Port | Method | Behavior |
|---|---|---|
| `WalletPort` | `hold_funds(customer_id: int, payment_reference: str, amount: Decimal) -> Hold` | Locks the customer's wallet row (`SELECT ... FOR UPDATE`), checks `available_balance() >= amount`, creates an `ACTIVE` hold keyed by `payment_reference`, and writes two audited ledger entries (`AVAILABLE -amount`, `HELD +amount`). Idempotent by `payment_reference`. Raises `InsufficientFundsError` if insufficient. |
| `WalletPort` | `capture_hold(payment_reference: str) -> None` | Transitions `ACTIVE -> CAPTURED` and writes an audited `CHARGE` entry (`HELD -amount`). Idempotent if already `CAPTURED`. |
| `WalletPort` | `release_hold(payment_reference: str, reason: str) -> None` | Transitions `ACTIVE -> RELEASED` and writes two audited `RELEASE` entries (`HELD -amount`, `AVAILABLE +amount`). Idempotent if already `RELEASED`. |
| `WalletPort` | `credit_fee_income(payment_reference: str, amount: Decimal) -> None` | Credits PayLink's system wallet (`AVAILABLE +amount`, `FEE_INCOME`) with an audit record. Idempotent per `payment_reference`. |
| `WalletPort` | `transfer_commission(payment_reference: str, agent_id: int, amount: Decimal) -> None` | Debits PayLink's system wallet (`AVAILABLE -amount`, `COMMISSION`) and credits the agent's wallet (`AVAILABLE +amount`, `COMMISSION`) with matching audit records. Idempotent per `payment_reference`. |
| `FeePort` | `calculate_fee(service_id: int, amount: Decimal, at: datetime) -> Decimal` | Resolves the service's category and biller; returns `0.00` if an active promotion covers `at.date()` for that biller; otherwise delegates to the category's configured `FeeStrategy`. |
| `FeePort` | `calculate_commission(fee: Decimal) -> Decimal` | Multiplies `fee` by the configured `commission_rule.rate` (default `0.4000`) and rounds `ROUND_HALF_UP` to 2 decimals. |
| `AccountBlockPort` | `block_account(account_id: int, reason: str, blocked_until: datetime) -> None` | Sets `account.status = BLOCKED`, `account.blocked_until = blocked_until`, and records an `audit_record`. |

### Transaction / Unit-of-Work Boundary (Agreement with Person B)
- All in-process calls share the caller's request-scoped SQLAlchemy `Session`.
- `WalletService`, `FeeService`, `AccountsService`, and `AuditService` call `session.flush()` when needed, **never** `session.commit()` inside port methods called by `PaymentService`.
- Payment Processing owns `commit()` / `rollback()` and commits before making external HTTP calls to billers.
- On `Failed -> Refunded`, Payment Processing calls `release_hold()` in the same DB transaction as the state transition; if anything fails, rolling back keeps the hold `ACTIVE` and payment `Failed`, and `FailedPaymentReleaseWorker` can safely retry because `release_hold()` is idempotent.
- **Additional Person B open questions resolved:**
  - Single-payment limits (`5.00`–`10,000.00` EGP) apply to bill `amount`; daily limits (`5,000.00` basic / `30,000.00` verified) apply to `total` of `Completed` + held payments.
  - Timezone for business dates and references is `Africa/Cairo`.
  - Velocity counts unique submitted attempts; `AccountsService.block_account` persists the 10-minute block.

---

## 3. Worked Double-Entry Ledger Example

Wallet balances are **never stored as mutable columns**; they are always computed from `ledger_entry`:

- `available_balance(wallet_id) = SUM(amount) WHERE balance_type = 'AVAILABLE'`
- `held_balance(wallet_id) = SUM(amount) WHERE balance_type = 'HELD'`

Every `ledger_entry` row has a non-null unique `audit_record_id` FK (`who`, `occurred_at`, `why`, `action`, `target_reference`).

### Scenario A: Sara pays an ElectroCo bill via an Agent (Completed)

1. **Top-up 500.00 EGP (simulated card):**

| Wallet | `entry_type` | `balance_type` | `amount` | `reference` | `audit.why` |
|---|---|---|---|---|---|
| Sara | `TOP_UP` | `AVAILABLE` | `+500.00` | `TOPUP-1` | Wallet top-up via SIMULATED_CARD |

*Balances:* Sara `AVAILABLE = 500.00`, `HELD = 0.00`.

2. **Hold 352.50 EGP (bill `350.00` + fee `2.50`) for `PAY-2026-000001`:**

| Wallet | `entry_type` | `balance_type` | `amount` | `reference` | `audit.why` |
|---|---|---|---|---|---|
| Sara | `HOLD` | `AVAILABLE` | `-352.50` | `PAY-2026-000001` | Reserve funds for payment PAY-2026-000001 |
| Sara | `HOLD` | `HELD` | `+352.50` | `PAY-2026-000001` | Reserve funds for payment PAY-2026-000001 |

*Balances:* Sara `AVAILABLE = 147.50`, `HELD = 352.50` (Total still `500.00`).

3. **ElectroCo confirms (`CONFIRMED`) → Capture hold + Credit fee income + Agent commission (40% of 2.50 = 1.00):**

| Wallet | `entry_type` | `balance_type` | `amount` | `reference` | `audit.why` |
|---|---|---|---|---|---|
| Sara | `CHARGE` | `HELD` | `-352.50` | `PAY-2026-000001` | Capture held funds for confirmed payment |
| PayLink | `FEE_INCOME` | `AVAILABLE` | `+2.50` | `PAY-2026-000001` | Service fee income for payment PAY-2026-000001 |
| PayLink | `COMMISSION` | `AVAILABLE` | `-1.00` | `PAY-2026-000001` | Agent commission payout (40% of fee) |
| Agent | `COMMISSION` | `AVAILABLE` | `+1.00` | `PAY-2026-000001` | Agent commission earned (40% of fee) |

*Final Balances:*
- Sara: `AVAILABLE = 147.50`, `HELD = 0.00` (paid `352.50` once)
- PayLink: `AVAILABLE = 1.50` (net fee retained: `2.50 - 1.00`)
- Agent: `AVAILABLE = 1.00` (40% of `2.50`)
- Biller settlement payable: `350.00`
- **Conservation check:** `147.50 + 1.50 + 1.00 + 350.00 = 500.00` (exact!).

### Scenario B: AquaCo refuses (`REFUSED`) → Release hold

Starting after step 2 above (`AVAILABLE = 147.50`, `HELD = 352.50`):

| Wallet | `entry_type` | `balance_type` | `amount` | `reference` | `audit.why` |
|---|---|---|---|---|---|
| Sara | `RELEASE` | `HELD` | `-352.50` | `PAY-2026-000002` | Release hold: AquaCo refused (AQ_ERR_OVERPAY) |
| Sara | `RELEASE` | `AVAILABLE` | `+352.50` | `PAY-2026-000002` | Release hold: AquaCo refused (AQ_ERR_OVERPAY) |

*Final Balances:* Sara `AVAILABLE = 500.00`, `HELD = 0.00`. No fee income and no commission entries are created.

---

## 4. Concurrency Guarantee (Hard Case 4)

When two payments arrive simultaneously for the same wallet:
1. `hold_funds()` locks the `wallet` row with `SELECT ... FOR UPDATE` (serialized per wallet in PostgreSQL).
2. Inside the lock, `available_balance()` is summed from `ledger_entry`.
3. Only the first transaction sees sufficient balance and inserts the `HOLD` entries.
4. The second transaction runs after the first commits, sees the reduced available balance, and raises `InsufficientFundsError`.
5. Result: **zero double charges and zero negative balances (NFR-2)**.

Both paths are covered in `tests/hard_cases/test_hard_case_4_concurrency.py`: the local SQLite variant (`WAL` + `BEGIN IMMEDIATE`, since SQLite ignores `FOR UPDATE`) and `test_hard_case_4_simultaneous_payments_postgres` (runs in CI against `TEST_DATABASE_URL` on the migrated schema and asserts that `FOR UPDATE` is emitted in SQL).

---

## 5. Seeded Money Configuration (Section 2.6)

- **Limit policies:** `BASIC` (`daily=5000.00`, `min=5.00`, `max=10000.00`), `VERIFIED` (`daily=30000.00`, `min=5.00`, `max=10000.00`)
- **Velocity policy:** `max_payments=5`, `window_seconds=60`, `block_minutes=10`
- **Fee rules:**
  - `ELECTRICITY`: Fixed `2.50` EGP
  - `WATER`: Fixed `2.50` EGP
  - `MOBILE_TOP_UP`: Percentage `1.5%` (`0.0150`), minimum `1.00` EGP
  - `INTERNET`: Tiered (`<= 200.00` → `2.00` EGP, `> 200.00` → `4.00` EGP)
- **Commission rule:** `40%` (`0.4000`) of service fee
- **System account:** `PayLink System Account` (`account_type=PAYLINK`) with its own wallet.

---

## 6. Out-of-Scope Decisions & Clarifications

### FR-27 (Completed-Payment Refund Requests) vs. Section 2.5 State Diagram
- **Which wins:** Section 2.5 wins — `Completed`, `Rejected`, and `Refunded` are strictly final states, and a `Completed` payment **never** transitions to `Refunded`. In PayLink, `Failed -> Refunded` refers exclusively to releasing an active hold on a payment the biller refused or never received.
- **Phase 2 scope:** FR-27 (*"A customer can request a refund of a completed payment; support approves it"*) is priority **Could** (optional) and is **out of scope / not implemented** in Phase 2. The `refund_request` table exists in migration `0002` to stay aligned with the Phase 1 ER diagram, and `LedgerEntryType.REFUND` is reserved, but no refund-request service or REST endpoints are exposed.
- **Intended future behavior (if implemented):** A post-completion refund would run as a separate `refund_request` workflow (`REQUESTED -> APPROVED / DECLINED`) that appends a new compensating `REFUND` ledger entry (`AVAILABLE +amount`) with its own `audit_record`, leaving the original `payment` row permanently in `Completed`.

### Authentication & Authorization on Admin and Support Endpoints
- **Phase 2 scope:** Authentication and RBAC middleware are **out of scope** for Phase 2 because the Student Brief does not require login, token issuance, or auth endpoints (and no auth owner was assigned across the team). Consequently, privileged endpoints — including `/accounts/{id}/block`, `/accounts/{id}/unblock`, `/customers/{id}/upgrade`, `/admin/fees/*`, `/admin/promotions`, and `/admin/limits/*` (as well as Person D's `/admin/*` catalog and reconciliation endpoints) — do not enforce caller authentication yet.
- **What is in place:** The `staff_user` table is seeded with `ADMIN` and `SUPPORT` roles (`app/core/seed.py`), and every privileged write records an immutable `audit_record` with the caller-supplied `who`, optional `staff_user_id`, `occurred_at`, `why`, `action`, and `target_reference` (FR-25).
- **Production path:** In production, an auth dependency (e.g., JWT/session verification with role checks) would be applied at the router/API-gateway layer in front of all admin and support routes and would populate `who` / `staff_user_id` from the verified principal instead of the request body.
