# Payment Engine Walkthrough (`app/modules/payments/` and `app/modules/fraud/`)

One-page cheat sheet for Person B (Payment Processing and Fraud Checks). Covers ownership, file layout, core flows, hard cases, live changes, configuration, and the known gaps to be honest about.

## 1. What this module owns (and does not own)

- **Owns:**
  - The payment life cycle: `Payment`, `PaymentState`, the State classes, and the state history (`PaymentStateChange`).
  - The orchestrator `PaymentService.create_and_pay` and the late-result entry point `PaymentService.apply_biller_result`.
  - Idempotency (hard case 1): request hashing and the key store (`InMemoryIdempotencyStore`, `SqlIdempotencyStore`).
  - The fraud rules and their order (`app/modules/fraud/`), built as a Chain of Responsibility.
  - The ports the engine needs from other modules (`ports.py`) and their test fakes (`tests/fakes/`).
  - Payment storage: ORM models for `payment`, `payment_state_change`, `idempotency_record`, and the repositories.
  - The payment REST endpoints, ADR-2 (how modules communicate), the two pattern notes, and `docs/contracts/payments.md`.
- **Does NOT own:**
  - Wallet holds, the ledger, fees and the 40% commission (Person A: `WalletService`, `FeeService`), account blocks and limit policies (`AccountsService`).
  - Biller protocols, adapters, the TopUpNet callback and the retry worker (Person C). The engine only talks to them through `BillerGateway`, `BillerRequest` and `BillerResponse`.
  - Catalog (Person D: `CatalogService`), notification delivery and the broker (Person D: the engine only calls `NotificationPort.publish`), reconciliation (Person D: it calls `apply_biller_result` through `PaymentServiceResolver`), and the migration that created the tables (Person D, `0002`).

## 2. Folder & file map

### `app/modules/payments/`
- `domain/payment.py` — `PaymentState` enum (8 states), `InvalidPaymentStateError`, `PaymentStateChange`, the `State` base class plus 8 state classes (`next_states()`, `can_move_to()`), `_state_for()`, and the `Payment` dataclass with `move_to(new_state, reason)`.
- `service.py` — `PaymentRequest` (frozen dataclass) and `PaymentService` (`create_and_pay`, `apply_biller_result`, request hashing, event publishing; blocks account for 10 minutes on `VELOCITY_EXCEEDED`, keeps `ACCEPTED` in `SentToBiller`, and ignores duplicate `NO_ANSWER` in `apply_biller_result`).
- `idempotency.py` — `InMemoryIdempotencyStore` (`get(key, hash)`, `save(key, hash, reference)`); raises `ConflictError` (HTTP `409`) when a key is reused with a different hash.
- `repository.py` — `PaymentRepository` protocol (`save`, `get_by_reference`, `spent_today`, `recent_attempts`) and `InMemoryPaymentRepository` (adds `record_attempt`; `spent_today` sums `amount + fee` across active spend states including `SENT_TO_BILLER`).
- `sql_repository.py` — `SqlPaymentRepository` and `SqlIdempotencyStore` (SQLAlchemy; `save` upserts by reference while preserving/updating `agent_id` and `service_id`, appends only new history rows, sums `amount + fee` in `spent_today`, and derives `recent_attempts` from `PaymentRecord.created_at` with `_normalize_utc`).
- `models.py` — ORM `PaymentRecord` (`payment`), `PaymentStateHistoryRecord` (`payment_state_change`), `IdempotencyRecord` (`idempotency_record`); matched to Person D's migration `0002`.
- `ports.py` — Protocols: `WalletPort` (`hold_funds`, `capture_hold`, `release_hold`, `transfer_commission`, `credit_fee_income`), `FeePort` (`calculate_fee`, `calculate_commission`), `CatalogPort` (`get_service`), `AccountBlockPort` (`block_account`), `NotificationPort` (`publish`), `BillerGateway` (`inquire`, `pay`, `query_status`).
- `types.py` — `RejectionReason`, `FraudContext`, `Hold`, `BillInquiry`, `BillerService` (the biller types come from `app/modules/billers/types.py`).
- `api.py` — routes under `/api/v1/payments`, explicit `get_payment_service()` wiring with dynamic `service_id` resolution via `_CatalogTrackingWrapper`, inquiry/history/agent-pay endpoints, error mapping for biller inquiries, and a fail-safe `_DefaultBiller` fallback returning `NO_ANSWER` when no adapter is available.

### `app/modules/fraud/`
- `rules.py` — `FraudRule` ABC (`check(ctx) -> RejectionReason | None`) and the rules `BlockedAccountRule`, `AmountRangeRule`, `DailyLimitRule`, `VelocityRule`.
- `chain.py` — `FraudChain.evaluate(ctx)` and `default_fraud_chain()`.

### Tests and fakes
- `tests/payments/` (43 tests): `test_payment_state.py` (21), `test_fraud_chain.py` (7), `test_idempotency.py` (3), `test_payment_service.py` (6), `test_sql_repository_and_api.py` (6).
- `tests/fakes/`: `fake_wallet.py`, `fake_biller.py`, `fake_catalog.py`, `fake_fees.py`, `fake_notifications.py`, `fake_account_block.py`.

### Docs
- `docs/contracts/payments.md`, `docs/adr/0002-how-modules-communicate.md`, `docs/patterns/payments/state-pattern.md`, `docs/patterns/fraud/chain-of-responsibility.md`.

## 3. Core flows

1. **`create_and_pay(request, now)`, step by step:**
  1. Hash the request: SHA-256 of canonical JSON (`payment_reference`, `customer_id`, `service_code`, `input_values`, `amount` as a string, `agent_id`; sorted keys, compact separators).
  2. Idempotency check: unknown key -> continue; same key and same hash -> return the stored payment; same key and different hash -> `ConflictError` (HTTP `409`).
  3. `catalog.get_service` -> `fees.calculate_fee(service_id, amount, now)` -> `total = amount + fee`.
  4. Read `spent_today` and `recent_attempts`, then `record_attempt` (so the count means attempts **before** this one). Build the `FraudContext` and run the chain.
  5. Fraud rejection -> if `VELOCITY_EXCEEDED` and `account_block` is wired, block the account for 10 minutes (`now + timedelta(minutes=10)`). Then `move_to(REJECTED, <reason>)`, save, store the key, publish `PAYMENT_FAILED`. **No wallet or biller call.**
  6. `wallet.hold_funds(customer_id, reference, total)`. An `InsufficientFundsError` -> `REJECTED` with `INSUFFICIENT_FUNDS`.
  7. `Initiated -> FundsHeld -> SentToBiller` (each state saved), then `biller.pay(BillerRequest(payment_reference, input_values, amount))`. The biller receives only `amount`; the customer pays `total` once.
  8. Apply the answer:
    - `CONFIRMED` -> `capture_hold`, `credit_fee_income(fee)`, `transfer_commission` (only when `agent_id` is set and the commission is above zero), state `Completed` (reason = biller transaction id).
    - `ACCEPTED` -> stay in `SentToBiller` with the hold kept until the biller callback arrives.
    - `REFUSED` -> `release_hold`, `Failed` then `Refunded` (reason = `failure_reason`).
    - `NO_ANSWER` -> `Unknown`, hold stays (never auto-refunded).
  9. Save, store the idempotency key, publish the event, return the `Payment`.
2. **Events:** `PAYMENT_COMPLETED` (Completed), `PAYMENT_FAILED` (Failed, Refunded, Rejected), `PAYMENT_PROCESSING` (everything else). Payload: `event_id` (`uuid4`), `payment_reference`, `customer_id`, `state`, `amount`, `fee`, `total` (all as strings) and `failure_reason`. Consumers deduplicate on `event_id`.
3. **`apply_biller_result(reference, response, agent_id=None)` (late results):**
  - Unknown reference -> `KeyError` (the API turns it into `404`).
  - A payment already `Completed`, `Failed`, `Rejected` or `Refunded` is returned unchanged with no wallet call, so a repeated call is safe.
  - Otherwise `CONFIRMED` -> capture, fee income, commission, `Completed`; `ACCEPTED` -> stay in `SentToBiller` with hold kept; `REFUSED` -> release, `Failed -> Refunded`; `NO_ANSWER` -> returned unchanged without saving or emitting a duplicate `PAYMENT_PROCESSING` event.
  - Callers: reconciliation (`PaymentServiceResolver`: `CONFIRMED` with `RECON-<reference>`, or `REFUSED` with "not in the biller settlement file") and `POST /api/v1/payments/{reference}/biller-result`. Person C's callback handler and retry worker take it as a callable, but `get_callback_handler()` still raises `503` ("not configured"), so the TopUpNet callback is not wired to it yet.
4. **State pattern (`domain/payment.py`):** each state class lists the states that may follow it. `Payment.move_to` asks `_state_for(self.state).can_move_to(new_state)`. If the move is not allowed it raises `InvalidPaymentStateError` and changes nothing; otherwise it appends a `PaymentStateChange(from, to, reason)` and sets the state.
  - Allowed moves (9): `Initiated -> FundsHeld | Rejected`; `FundsHeld -> SentToBiller`; `SentToBiller -> Completed | Failed | Unknown`; `Unknown -> Completed | Failed`; `Failed -> Refunded`.
  - Final states: `Completed`, `Rejected`, `Refunded`. `Failed` is transient. There is no `Unknown -> Refunded` move.
5. **Chain of Responsibility (`fraud/`):** rules run in this order and the first rejection wins:
  1. `BlockedAccountRule` -> `ACCOUNT_BLOCKED`.
  2. `AmountRangeRule` -> `BELOW_MINIMUM` or `ABOVE_MAXIMUM`.
  3. `DailyLimitRule` -> `DAILY_LIMIT_EXCEEDED` when `spent_today + total > daily_limit`.
  4. `VelocityRule` -> `VELOCITY_EXCEEDED` when `recent_attempts >= max_payments`.

   `FraudChain.evaluate` loops over an ordered list and stops at the first rejection (the ordered-list form of the pattern, no `next` links). Rules only read the `FraudContext`; they never touch the database.
6. **Storage:** `SqlPaymentRepository.save` finds the row by `reference`, inserts it or updates `state` (preserving `service_id` and `agent_id`, and updating missing `agent_id` or default `service_id == 1` when provided), and appends only the history entries that are not stored yet. Both `InMemoryPaymentRepository` and `SqlPaymentRepository` `spent_today` sum `amount + fee` (`total`) for today's payments in `Completed`, `FundsHeld`, `SentToBiller` and `Unknown`. `SqlPaymentRepository.recent_attempts` queries `payment.created_at` with `_normalize_utc` (and `record_attempt` is a no-op because SQL derives attempts from persisted rows). `SqlIdempotencyStore` stores the key, the request hash and the `payment_id` (the key is unique).
7. **HTTP (`/api/v1/payments`):**

| Method and path | Body | Result |
| :--- | :--- | :--- |
| `POST /api/v1/payments` | `idempotency_key`, `payment_reference`, `customer_id`, `service_code`, `input_values`, `amount`, optional `agent_id` and `who` | `201` with `{reference, customer_id, amount, fee, state}`; same key with another body -> `409` |
| `GET /api/v1/payments/{reference}` | none | `200` payment, or `404` |
| `POST /api/v1/payments/{reference}/biller-result` | `result`, `biller_txn_id`, `failure_reason`, `agent_id`, `who` | `200` payment, or `404` |
| `POST /api/v1/payments/inquiry` | `customer_id`, `service_code`, `input_values`, `amount` | `200` inquiry breakdown; `422` / `501` / `503` on biller inquiry errors |
| `GET /api/v1/payments/{reference}/history` | none | `200` state history list, or `404` |
| `POST /api/v1/payments/agent-pay` | `idempotency_key`, `payment_reference`, `customer_id`, `agent_id`, `service_code`, `input_values`, `amount`, optional `who` | `201` payment (delegates to `create_payment`) |

   Each write adds an audit row (`PAYMENT_CREATE`, `PAYMENT_BILLER_RESULT`) and then calls `db.commit()`. `get_payment_service()` wires the real `SqlPaymentRepository`, `SqlIdempotencyStore`, `CatalogService`, `FeeService`, `WalletService`, dynamic `service_id` tracking via `_CatalogTrackingWrapper`, the biller through `BillerFactory.for_biller_code(<catalog biller_code>)` (with fail-safe `NO_ANSWER` fallback if missing), and `build_event_publisher(db)`.

## 4. Hard cases & error safety

- **Hard Case 1 (duplicate request):** the same key and body return the stored payment with exactly one biller call (`test_duplicate_request_with_same_key_is_idempotent`). The same key with a different body raises `ConflictError` -> `409` (`test_same_key_with_different_payload_raises_conflict` and an API test). Proven for requests that arrive one after the other; see gap 3 for simultaneous ones.
- **Hard Case 2 (slow biller -> Unknown, money stays held):** a `NO_ANSWER` answer gives `Unknown` and the hold stays held; `test_unknown_outcome_can_be_reconciled_to_completed` then resolves it to `Completed` through `apply_biller_result`. The 10-second timeout itself lives in Person C's adapters (`BILLER_TIMEOUT_SECONDS`); the engine only treats `NO_ANSWER` as unknown.
- **Insufficient funds and blocked account:** saved as `Rejected` (not raised as errors) and the biller is never called (`test_insufficient_funds_rejects_payment`, `test_blocked_account_is_rejected_without_calling_biller`).
- **Refusal:** `REFUSED` releases the hold and ends `Refunded` (`test_biller_refused_releases_hold_and_marks_failed`).
- **Money:** `Decimal` everywhere, stored as `NUMERIC(19,2)`, sent in events as strings.
- **Notifications cannot decide a payment:** the engine only calls `NotificationPort.publish`; delivery and retries belong to Person D.

## 5. How to make a live change in 20 minutes

**A. Add a fraud rule**
1. Add a class in `app/modules/fraud/rules.py` with `check(self, ctx: FraudContext) -> RejectionReason | None`.
2. If it needs a new reason, add the value to `RejectionReason` in `payments/types.py` (the database column holds up to 30 characters). If it needs new data, add a field to `FraudContext` and fill it in `PaymentService.create_and_pay` (and in the test helper that builds a context).
3. Insert it at the right position in `default_fraud_chain()` (`fraud/chain.py`). Order matters: the first rejection wins.
4. Add a test in `tests/payments/test_fraud_chain.py`. `PaymentService` itself does not change when no new data is needed.

**B. Allow a new state or move**
1. Add the value to `PaymentState`.
2. Add a `State` subclass whose `next_states()` lists the allowed next states, register it in `_state_for()`, and add the new state to the `next_states()` of the state that leads to it.
3. Add the pair to `ALLOWED_MOVES` in `tests/payments/test_payment_state.py` and run the suite.
4. The `payment.state` column is a 30-character string with no value check in the migration, so no migration is needed unless the name is longer.

## 6. Configuration quick reference

| Setting | Where | Default | Notes |
| :--- | :--- | :--- | :--- |
| `PaymentRequest.min_payment` | `payments/service.py` | `1.00` | Code default; see gap 1. |
| `PaymentRequest.max_payment` | `payments/service.py` | `100000.00` | Code default. |
| `PaymentRequest.daily_limit` | `payments/service.py` | `250000.00` | Code default. |
| `PaymentRequest.max_payments` | `payments/service.py` | `10` | Attempts allowed inside the window. |
| `PaymentRequest.velocity_window_seconds` | `payments/service.py` | `3600` | Window for the velocity rule. |
| `PaymentRequest.is_blocked` | `payments/service.py` | `False` | Filled by the caller. |
| `idempotency_key`, `payment_reference` | `payments/api.py` | max length `64` | Same limit as the database columns. |
| `EVENT_BUS` | `app/broker/factory.py` (Person D) | see ADR-4 | Chooses the in-process bus or Redis; the engine is unchanged. |

*Where the real numbers live:* the per-level limits, the velocity policy, the fees and the 40% commission belong to Person A (`AccountsService.get_limit_policy`, `get_velocity_policy`, `FeeService`).

## 7. Known gaps and limits (know these before the discussion)

1. **Account policy lookup uses DB policies with fallback.** `_resolve_account_policies` reads `Account` status and `verification_level`, queries `LimitPolicy` and `VelocityPolicy`, and falls back to `PaymentRequest` defaults if records are missing or an error occurs (policy ownership remains with `AccountsService`).
2. **Documented variances from `docs/contracts/payments.md`:** the client sends `idempotency_key` and `payment_reference` in the JSON body (instead of an `Idempotency-Key` header and DB sequence); `POST` returns `201` consistently (no `202` while pending or `422` for rejected payments); and `agent_id` comes from the request body instead of auth context.
3. **Simultaneous duplicates (mitigated at store layer):** `SqlIdempotencyStore.save` now catches `IntegrityError` on concurrent inserts and raises `ConflictError` when the stored `request_hash` differs. A full two-phase commit (inserting and committing the payment + key before calling the biller) remains an optional future hardening step.
4. **No retry worker for `Failed` hold release.** A payment already in `Failed` is never retried for release (belongs to the billers/workers layer).
