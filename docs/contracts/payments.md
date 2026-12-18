# Payment Engine contract, v1.0

**Owner:** Person B (Payment Processing and Fraud Checks)  
**Consumers:** API, Accounts and Wallet, Biller Catalog, Biller Integration, Fees and Commissions, Notifications, Reconciliation, support  
**Status:** v1.0, agreed through pull request review. `[Official]` = fixed by the brief or Phase 1 files; `[Proposed]` = our own choice.
## 0. As built in Phase 2 (read this first).

This contract was written in Phase 1, and its `[Proposed]` parts were choices to agree on. This section records what the team built and why, so the rest of the document is read against it. Where a line below and a later section disagree, this section is the current behaviour.

| Topic | Phase 1 proposal | Built in Phase 2 | Why |
|---|---|---|---|
| Request shape | `Idempotency-Key` header and `{"inquiry_id": 91}`; reference from a DB sequence | JSON body with `idempotency_key`, `payment_reference` (client-generated, unique, max 64), `customer_id`, `service_code`, `input_values`, `amount`, optional `agent_id` and `who`. The quote comes from `POST /api/v1/payments/inquiry` and is not stored. | Every client (load test, mock flows, UI) sends one JSON body; the unique `payment.reference` index already guards duplicates. |
| Agent identity | From authentication, `POST /api/v1/agents/payments` | `agent_id` in the body of `POST /api/v1/payments/agent-pay` | The system has no authentication layer; the brief does not ask for one. |
| Status codes | `201` resolved, `202` pending, `422` rejected, `200` replay | `201` for `Completed`, `Refunded` and `Rejected`; `202` for `Unknown` and `SentToBiller`; `200` for a replay; `409` for a key reused with another body; `404` for an unknown customer; `503` when limits are not configured | A `Rejected` payment is a stored resource with a reference, so it is created (`201`); `rejection_reason` in the body gives the clear reason (FR-18). |
| Response body | `reference, amount, fee, total, state, rejection_reason, failure_reason` | The same, plus `customer_id` | As proposed. |
| Idempotency | Insert `Payment` (`Initiated`) then its key, in one transaction | As proposed: the payment and key are claimed before any money moves. A simultaneous duplicate waits for the first transaction and returns its result. | Hard case 1. |
| Transaction boundary | Commit before the biller call | One transaction per request, including the biller call. `Failed` and `Refunded` are saved together, so there is no `FailedPaymentReleaseWorker`, and a synchronous biller call never leaves a stale `SentToBiller`, so there is no `SentToBillerUnknownSweeper`. | Simpler and atomic. If the process dies after the biller confirmed, the whole request rolls back and the nightly reconciliation flags the payment as `NOT_FOUND_IN_PAYLINK` for support. |
| State history | First row `[*] -> Initiated` | History starts at the first move (`Initiated -> ...`); `Initiated` is the stored starting state | No information is lost; every move after creation has a row. |
| Limits | From configuration | `limit_policy` and `velocity_policy` are read on every payment; if they are missing the payment is refused (`503`), never paid with code values | Brief section 2.6: configuration, not code. |
| Late results | Callback, retry and sweepers call `apply_biller_result`; `PaymentBecameUnknown` event | `apply_biller_result` is called by reconciliation, `POST /{reference}/biller-result`, and Person C's TopUpNet callback route and 1/5/15-minute re-query worker. There is no `PaymentBecameUnknown` event; scheduling the re-queries is Person C's. | Ownership split in section 5. |
| History list | `GET /api/v1/payments?limit=...` | Not built. Customer history is `GET /api/v1/wallets/{id}/history` (Person A, FR-3); support uses `GET /api/v1/payments/{reference}` and `/history` (FR-20). | Covers FR-3 and FR-20 without a second list. |

## 1. Scope.

Payment Processing owns bill inquiries and quotes, payment creation, idempotency, orchestration, payment state and state history, and applying biller outcomes. Fraud Checks owns the ordered payment rules and their rejection reasons. Payment Processing calls other modules through the interfaces in section 7. It does not own wallet ledger entries, fee policy, catalog data, biller protocols or callback validation, notification delivery, or reconciliation files. `[Official]`

## 2. State machine.

`[Official]` These are the state diagram's allowed state transitions. `[*]` denotes creation or a final state marker, not a stored `PaymentState`.

| From | Event | To | Who triggers it |
|---|---|---|---|
| `[*]` | Payment request accepted for processing | `Initiated` | `PaymentService.create_payment` |
| `Initiated` | Fraud passes and wallet hold succeeds | `FundsHeld` | Payment orchestrator |
| `Initiated` | Fraud fails or wallet reports insufficient funds | `Rejected` | Payment orchestrator |
| `FundsHeld` | Request is sent to biller | `SentToBiller` | Payment orchestrator, immediately before adapter call |
| `SentToBiller` | Biller confirms | `Completed` | `apply_biller_result` |
| `SentToBiller` | Biller authoritatively refuses | `Failed` | `apply_biller_result` |
| `SentToBiller` | No answer within timeout | `Unknown` | Timeout monitor calls `apply_biller_result` |
| `Unknown` | Biller later confirms by callback, retry, or settlement | `Completed` | Callback/retry/reconciliation calls `apply_biller_result` |
| `Unknown` | Biller authoritatively refuses, or reconciliation proves no payment | `Failed` | Callback/retry/reconciliation calls `apply_biller_result` |
| `Failed` | Hold is released to wallet | `Refunded` | Payment refund finalizer |

A `PaymentStateChange` row is inserted in the same transaction as every state update, with `from_state`, `to_state`, reason, and timestamp; the initial `Initiated` row has `from_state = NULL`. No row is added for an idempotent no-op. `[Official]`

`Failed` is a short-lived resolution state, not a final state: only `Completed`, `Rejected`, and `Refunded` are final. `[Official]` On a refusal, commit the transition to `Failed`; then release the hold and commit `Failed -> Refunded` in the same database transaction as the wallet release ledger entries and hold status update. `[Proposed]` If release fails, roll back that release transaction: payment remains `Failed`, hold remains held, and no failure notice is sent. Person B owns `FailedPaymentReleaseWorker`, which retries the idempotent release; a retry must not create a second release. The diagrams do not specify this failure boundary; Person A (wallet owner) must agree.

## 3. Payment data and idempotency (hard case 1).

`[Official]` Money is EGP `Decimal`, persisted as `DECIMAL(19,2)` and serialized as fixed two-decimal strings. The biller receives `amount`; the customer pays `total = amount + fee` once. `total` is a computed `Payment.total()` value, not a `payment` table column in the ER diagram.

| Record | Fields and types |
|---|---|
| `Payment` | `id: int`; `reference: str` (unique, max 64); `customer_id: int`; `agent_id: int | None`; `service_id: int`; `inquiry_id: int | None` (unique); `amount: Decimal`; `fee: Decimal`; `state: PaymentState`; `rejection_reason: RejectionReason | None`; `failure_reason: str | None`; `created_at: datetime`; `total() -> Decimal` |
| `PaymentStateChange` | `payment_id: int`; `from_state: PaymentState | None`; `to_state: PaymentState`; `reason: str`; `changed_at: datetime` |
| `IdempotencyRecord` | `payment_id: int` (unique, not null); `idempotency_key: str` (unique, max 64); `request_hash: str` (SHA-256 hex); `created_at: datetime` |
| `BillInquiry` | `id: int`; `customer_id: int`; `service_id: int`; `input_values: dict[str, str]`; `amount_due: Decimal`; `fee: Decimal`; `total: Decimal`; `inquired_at: datetime` |
| `RetryAttempt` | `id: int`; `biller_request_id: int`; `attempt_number: int` (1–3); `scheduled_at: datetime`; `result: BillerResult | None` |

`[Proposed]` Generate `PAY-YYYY-NNNNNN` from a database sequence: use `nextval('payment_reference_seq')`, combine it with the current year in the configured business timezone (`Africa/Cairo`), and left-pad the sequence value to at least six digits. A single sequence is safe under concurrency and is never reset; rely on the unique `payment.reference` constraint as a backstop. Confirm the timezone and width rule with the schema owner.

The client (mobile app or agent terminal) supplies a UUID/string, max 64 characters, in `Idempotency-Key`; it is never sent to a biller. Hash canonical JSON for the authenticated customer, service/inquiry, and agent context. `[Official]` In one transaction, insert the `Payment` as `Initiated` first, then insert its `IdempotencyRecord` with the required non-null `payment_id`. If the key's unique constraint fails, roll back the entire transaction, compare the request hash with the winner's record, and return the winner's stored `Payment` for the same body; a different body returns `409`. No hold or biller call is repeated.

| Request | Result |
|---|---|
| Same key, same canonical body | Roll back the losing insert transaction and return the winner's stored `Payment` (current state). No new payment, hold, or biller call. |
| Same key, different body | Roll back and return `409 IdempotencyKeyConflict`; no new payment or side effect. |
| Two identical requests at the same instant | The unique-key constraint elects one creator; the losing transaction rolls back and loads the winner's `Payment`. There is one payment and one charge. |

## 4. Pay flow.

`[Official]` Ordered flow follows `sequence-pay-bill.puml`:

1. **Inquiry:** `PaymentService.inquire_bill` calls the catalog and biller adapter, then Fee Service; persist amount, fee, and total in `BillInquiry` and return the quote.
2. **Confirm:** customer confirms the inquiry; an agent supplies the customer and inquiry while the agent identity comes from authentication.
3. **Idempotency and create:** in one transaction insert the `Payment` as `Initiated`, then insert the `IdempotencyRecord` that references it. If the key is already present, the unique constraint rolls back the whole transaction; compare hashes and return the winner's stored `Payment`, or `409` for a different body.
4. **Fraud:** run the rules in section 6; a rejection records `Rejected` and does not call the biller.
5. **Hold:** wallet holds `total`. On success record `FundsHeld`; insufficient funds records `Rejected` with `INSUFFICIENT_FUNDS`.
6. **Prepare send:** persist the `BillerRequest`, move to `SentToBiller`, and commit. Then call the adapter **outside** the transaction and without a payment row lock; no database lock is held during the 10-second HTTP call.
7. **Apply result:** apply the normalized response below and return the payment resource.

| `BillerResponse.result` | Payment state | Wallet call | Notification | Audit | Initial HTTP response |
|---|---|---|---|---|---|
| `CONFIRMED` | `SentToBiller`/`Unknown -> Completed` | Capture held `total`; credit fee income; transfer 40% of fee to agent, if any | `PAYMENT_COMPLETED` | State-change rows; wallet audits each ledger entry | `201` with `Completed` |
| `REFUSED` | `SentToBiller`/`Unknown -> Failed -> Refunded` | Release held `total` | `PAYMENT_FAILED` after release succeeds | Both state changes; wallet audits release entries | `201` with `Refunded`; if release needs retry, `202` with `Failed` |
| `ACCEPTED` | Remains `SentToBiller` | None; keep hold | `PAYMENT_PROCESSING` | Record biller response; no state-change row | `202` with `SentToBiller` |
| `NO_ANSWER` | `SentToBiller -> Unknown` | None; keep hold | `PAYMENT_PROCESSING` | State-change row and timeout/retry audit | `202` with `Unknown` |

Fraud, blocked-account, and insufficient-funds rejections are persisted as `Rejected` and do not call the biller. Fraud/blocked-account rejection makes no wallet call; insufficient funds is returned by the attempted hold. Respond `422 Unprocessable Entity` with `{"reference":"PAY-2026-000001","amount":"350.00","fee":"2.50","total":"352.50","state":"Rejected","rejection_reason":"ACCOUNT_BLOCKED","failure_reason":null}`. Use `INSUFFICIENT_FUNDS` for insufficient balance, `ACCOUNT_BLOCKED` for a blocked account, or `BELOW_MINIMUM`, `ABOVE_MAXIMUM`, `DAILY_LIMIT_EXCEEDED`, or `VELOCITY_EXCEEDED` for the corresponding fraud rejection; the JSON shape is the same.

The customer pays `total` once; the biller receives only `amount`. Fee income and agent commission happen only on completion. `[Official]` A `202` response says the payment is being processed. `[Official]`

## 5. apply_biller_result and late results.

Signature: `PaymentService.apply_biller_result(payment_reference: str, response: BillerResponse) -> Payment`. It locks the payment row (`SELECT ... FOR UPDATE`), applies only an allowed transition, and uses payment-reference-scoped idempotency keys for wallet actions. `[Proposed]` Calls below are inside the state/ledger transaction except the external biller call, which has already finished.

| Current state | `CONFIRMED` | `REFUSED` | `ACCEPTED` | `NO_ANSWER` |
|---|---|---|---|---|
| `SentToBiller` | Capture/credit/commission once; `Completed` | `Failed`, then release and `Refunded` | Stay `SentToBiller`; hold remains | `Unknown`; schedule retries |
| `Unknown` | Capture/credit/commission once; `Completed` | `Failed`, then release and `Refunded` | Stay `Unknown`; keep existing retry schedule | Stay `Unknown`; do not create a second schedule |
| `Failed` | Keep state; log conflicting late confirmation for reconciliation | Retry idempotent release; on success `Refunded` | Keep state; log stale result | Keep state; do not reopen retries |
| `Completed` | Return unchanged | Return unchanged; log conflict | Return unchanged | Return unchanged |
| `Refunded` | Return unchanged; log conflicting late confirmation | Return unchanged | Return unchanged | Return unchanged |
| `Rejected` | Keep state; log impossible biller result | Keep state; log impossible result | Keep state; log impossible result | Keep state; log impossible result |
| `Initiated` or `FundsHeld` | Reject as invalid ordering; no side effect | Same | Same | Same |

Unknown is never refunded automatically. A `NOT_FOUND` result from a retry is `NO_ANSWER`, not proof of non-payment; only an authoritative refusal or reconciliation proving absence may resolve `Unknown -> Failed -> Refunded`. `[Official]`

`[Official]` Billers contract 2.4 assigns callback validation and the biller re-query worker to Person C, and PaymentService owns `apply_biller_result`. `[Proposed]` Person C creates the three unique `retry_attempt` rows when `Unknown` begins, at T+1 minute, T+6 minutes, and T+21 minutes, and runs the TopUpNet 5-minute callback timeout monitor. Person B owns `SentToBillerUnknownSweeper`: it moves stale `SentToBiller` payments for synchronous live billers to `Unknown` after the 10-second timeout by calling `apply_biller_result(..., NO_ANSWER)`. The sweeper excludes `NETCO` and TopUpNet during its 5-minute callback wait; Person C's callback timeout monitor handles TopUpNet after that window. Person B also owns `FailedPaymentReleaseWorker`, which retries failed hold releases. A late callback while `SentToBiller` or `Unknown` is accepted; duplicates or results after finalization have no wallet, state, or notification side effects.

## 6. Fraud chain.

`[Proposed]` Rules run in this order, stopping at the first rejection. Interface: `FraudRule.check(payment: Payment) -> RejectionReason | None`.

| Rule | Inputs | Rejects with |
|---|---|---|
| `BlockedAccountRule` | Customer/account ID and current blocked status/expiry | `ACCOUNT_BLOCKED` |
| `AmountLimitRule` | `payment.amount` | `BELOW_MINIMUM` if below 5 EGP; `ABOVE_MAXIMUM` if above 10,000 EGP |
| `DailyLimitRule` | Verification level, today's completed totals, held funds, proposed payment total | `DAILY_LIMIT_EXCEEDED` if it would exceed 5,000 EGP (basic) or 30,000 EGP (verified) |
| `VelocityRule` | Account ID, unique payment attempts in trailing 60 seconds | `VELOCITY_EXCEEDED` when this is payment 6; reject it and block the account for 10 minutes |

The daily rule counts `Completed` payments and funds still held (including `FundsHeld`, `SentToBiller`, `Unknown`, or `Failed`); it excludes `Rejected` and `Refunded`. `[Official]` `INSUFFICIENT_FUNDS` is set by the wallet result, not a fraud rule. Limit values belong in configuration, not code. `[Official]`

`[Proposed]` Fraud detects velocity; Accounts owns the persisted block through `AccountsService.block_account(account_id, reason, blocked_until)`. Payment creation fails closed if the block cannot be recorded and raises an operational alert. Whether velocity counts all unique attempts or only funded/sent payments, and whether single-payment limits apply to `amount` or `total`, need agreement; this contract proposes attempts and `amount`, while daily totals use `total`.

## 7. Interfaces.

All in-process modules share one request-scoped database session (unit of work). Payment Processing owns commit/rollback; wallet functions use that session and never commit by themselves. The unit of work commits before an external biller call, so no database transaction or row lock is held during the HTTP wait. Wallet hold, capture, and release operations are keyed by `payment_reference`, not by `hold_id`. `[Proposed]`

### (a) Payment Processing provides

`[Proposed]` Python signatures:

```python
PaymentService.inquire_bill(customer_id: int, service_code: str, input_values: dict[str, str], amount_due: Decimal | None = None) -> BillInquiry
PaymentService.create_payment(customer_id: int, inquiry_id: int, idempotency_key: str) -> Payment
PaymentService.pay_as_agent(agent_id: int, customer_id: int, inquiry_id: int, idempotency_key: str) -> Payment
PaymentService.get_payment(payment_reference: str, requester_id: int) -> Payment
PaymentService.list_history(customer_id: int, limit: int = 50, cursor: str | None = None) -> Page[Payment]
PaymentService.apply_biller_result(payment_reference: str, response: BillerResponse) -> Payment
```

Exceptions: `PaymentNotFoundError`, `InquiryNotFoundError`, `IdempotencyKeyConflictError`, `ValidationError`, `InvalidPaymentStateError`, `UnauthorizedPaymentAccessError`. Insufficient funds and fraud rejection are persisted `Rejected` payments, not exceptions. A biller timeout is `NO_ANSWER`, not an exception to the API.

| HTTP endpoint | Request JSON | Response JSON and status |
|---|---|---|
| `POST /api/v1/payments/inquiries` | `{"service_code":"ELECTROCO","input_values":{"meter_number":"M-123"}}` (TopUpNet may include `"amount_due":"50.00"`) | `200`: `{"inquiry_id":91,"amount":"350.00","fee":"2.50","total":"352.50","currency":"EGP"}`; invalid fields `422`; unavailable inquiry `502`. |
| `POST /api/v1/payments` (`Idempotency-Key` header) | `{"inquiry_id":91}` | New result: `201` when resolved or `202` while pending; a `Rejected` payment returns `422` with the rejection JSON above. An identical replay returns the winner's stored `Payment` with `200`; a different body returns `409`. |
| `POST /api/v1/agents/payments` (`Idempotency-Key` header) | `{"customer_id":42,"inquiry_id":91}` | `201` when resolved or `202` while pending; a `Rejected` payment returns `422`; replay/conflict as above. Agent ID is from authentication. |
| `GET /api/v1/payments/{reference}` | No body | `200`: payment JSON; unknown/inaccessible reference `404`. |
| `GET /api/v1/payments?limit=50&cursor=...` | No body | `200`: `{"items":[...],"next_cursor":"..."}`; newest first. |

Payment response: `{"reference":"PAY-2026-000001","amount":"350.00","fee":"2.50","total":"352.50","state":"Unknown","rejection_reason":null,"failure_reason":null}`. Money is always a two-decimal string. `[Official]`

After commit, Payment Processing publishes these proposed events in process (no outbox): `PAYMENT_PROCESSING`, `PAYMENT_COMPLETED`, and `PAYMENT_FAILED` for Notifications, with `{event_id, payment_reference, customer_id, state, amount, fee, total, failure_reason}`. It also publishes `PaymentBecameUnknown` with `{payment_reference, biller_code, unknown_at}` for Person C to schedule retries. `[Proposed]` Consumers deduplicate by `event_id`; a state event is emitted once per transition.

### (b) Payment Processing consumes

`[Proposed]` No contracts for these modules were present in `docs/contracts/`; owners A or D must agree to the marked signatures. Billers signatures below follow `billers.md` 2.1; no other contract is rewritten.

| Module | Function/signature used | Owner | Status |
|---|---|---|---|
| Accounts and Wallet | `hold_funds(customer_id: int, payment_reference: str, amount: Decimal) -> Hold`; `capture_hold(payment_reference: str) -> None`; `release_hold(payment_reference: str, reason: str) -> None` | Person A | `[Proposed: needs Person A to agree]` |
| Wallet / commission | `transfer_commission(payment_reference: str, agent_id: int, amount: Decimal) -> None` | Person A | `[Proposed: needs Person A to agree]` |
| Fees and Commissions | `FeeService.calculate_fee(service_id: int, amount: Decimal, at: datetime) -> Decimal` | Person A | `[Proposed: needs Person A to agree]` |
| Biller Catalog | `CatalogService.get_service(service_code: str) -> BillerService` | Person D | `[Proposed: needs Person D to agree]` |
| Notifications | `NotificationPublisher.publish(event_name: str, payload: dict[str, object]) -> None` | Person D | `[Proposed: needs Person D to agree]` |
| Account blocking | `AccountsService.block_account(account_id: int, reason: str, blocked_until: datetime) -> None` | Person A | `[Proposed: needs Person A to agree]` |
| Biller Integration | `BillerAdapter.inquire(inquiry: BillInquiry) -> Decimal`; `pay(request: BillerRequest) -> BillerResponse`; `query_status(reference: str) -> BillerResponse` | Person C | Agreed in `billers.md` 2.1 |
| Biller Integration | `BillerFactory.for_service(service: BillerService) -> BillerAdapter`; maps configured code/version and injects timeout/base URL | Person C | `[Proposed: needs Person C to agree]`; behavior agreed |
| Biller Integration | `BillerResponse(result: BillerResult, biller_txn_id: str | None = None, error_code: str | None = None, failure_reason: str | None = None)` | Person C | Agreed in `billers.md` 2.1 |

## 8. Tests and fakes.

**Hard case 1 — duplicate request.** Given a client sends a payment with key K and body B, when it repeats B with K (including concurrently), then both responses identify the same payment reference, there is one hold/biller call/charge, and the duplicate receives the winner's stored `Payment`. Given it sends body C with K, when the request is retried, then it gets `409` and no side effect.

**Hard case 2 — 12-second ElectroCo.** Given ElectroCo takes 12 seconds, when the 10-second timeout fires, then state is `Unknown`, response is `202`, customer receives `PAYMENT_PROCESSING`, and the full hold remains. Later status resolution may complete or refund only after authoritative outcome.

**Velocity.** Given five unique payment attempts in the prior 60 seconds, when the sixth is submitted, then it is rejected with `VELOCITY_EXCEEDED`, Accounts blocks the account for 10 minutes, and later attempts return `ACCOUNT_BLOCKED`.

**Duplicate apply.** Given `apply_biller_result(ref, CONFIRMED)` completed once, when called again with the same result, then it returns the same `Completed` payment and adds no charge, fee credit, commission, state row, or notification.

| Fake | Methods | Switches |
|---|---|---|
| Wallet fake | `hold_funds`, `capture_hold`, `release_hold`, `transfer_commission` | sufficient/insufficient funds; fail next hold/capture/release/transfer; deduplicate by payment reference |
| Biller fake | `inquire`, `pay`, `query_status` | each `BillerResult`; 12-second delay; timeout/no answer; authoritative refusal and failure reason; late result |
| Catalog fake | `get_service` | known/unknown service; service category and configured limits |
| Fee fake | `calculate_fee` | fixed, percentage, tiered, promotion-active fee; fee error |

## 9. Open questions and conflicts.

| Gap or conflict | Proposed answer | Agreement needed from |
|---|---|---|
| `billers.md` 2.4 calls `Failed` terminal and returns early, but also says `Failed -> Refunded`; the state diagram permits that transition and the brief makes only `Completed`, `Rejected`, `Refunded` final. | Treat `Failed` as transient; repeated refusal resumes release, and only `Completed`, `Rejected`, `Refunded` are final. | Person C |
| `sequence-pay-bill.puml` leaves refusal release to the refund sequence; release failure behavior and atomic boundary are unspecified. | Persist `Failed`; atomically release wallet hold and transition to `Refunded`; Person B retries safely if release fails. | Person A (wallet owner) and Person B |
| Retry worker ownership is specified, but creation of the three `retry_attempt` rows is not; callback timeout ownership is also not explicit. | Person C creates rows and owns the TopUpNet 5-minute timeout monitor, then calls `apply_biller_result`. | Person C |
| Payment ER has no `total` column or reference sequence; class diagram uses idempotency `key`, while ER uses `idempotency_key`. | Derive total as amount + fee; use a database sequence for references; use DB name `idempotency_key`. | Schema owner |
| Idempotency ER has no response snapshot. | Return the winner's stored `Payment` after the losing transaction rolls back; compare hashes and return `409` on a different body. | Person B / API owner |
| The brief gives thresholds but not whether single-payment limits apply to bill amount or customer total, nor whether velocity counts rejected attempts. | Use bill `amount` for 5–10,000 EGP, daily `total` for completed and held funds, and unique submitted attempts for velocity. | Person A or D |
| No contracts exist for wallet, fees, catalog, notifications, account blocking, HTTP routes, or event payloads. | Use section 7 signatures; Person A owns wallet, commission, fees, and account blocking; Person D owns catalog and notifications. Publish events in process after commit. | Person A, Person D, and API owner |
| Fraud detects a velocity breach, but the owner of persistent account blocks is unspecified. | Accounts (Person A) owns `block_account`; Fraud/Payment triggers it on the sixth attempt. | Person A |
| Events are published in process after commit rather than through an outbox. | Keep this contract; agree how notification/retry delivery is recovered if the process stops after commit but before publish. | Person B and Person D |
| `PAY-YYYY-NNNNNN` does not specify the year timezone or behavior after the sequence exceeds six digits. | Use the configured `Africa/Cairo` year and a database sequence padded to at least six digits; agree the width rule with the schema owner. | Schema/API owner |