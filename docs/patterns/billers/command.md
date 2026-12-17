# Pattern note: Command (RequeryPaymentCommand)

- **Module:** billers (`app/modules/billers/commands/requery_payment.py`, path per `docs/contracts/billers.md` Section 2.4; file not attached)
- **Owner:** Person C (Abdelrahman)
- **Tests:** `UNKNOWN` (no Command test file attached; test counts `UNKNOWN`)

## 1. Problem

When a live or asynchronous biller times out (`> 10s`), returns HTTP `5xx`, or misses the
TopUpNet callback window (`TOPUPNET_CALLBACK_TIMEOUT_SECONDS = 300`, default 5 minutes), the
payment enters `Unknown` with funds still held rather than auto-refunding. A retry worker
(`C8`) must poll due `retry_attempt` rows (`scheduled_at <= now()` and `result IS NULL`),
re-query the biller at cumulative delays (`60s`, `300s`, `900s` — i.e., `T + 1m`, `T + 6m`,
`T + 21m`), record `retry_attempt.result`, and pass final outcomes back to
`PaymentService.apply_biller_result(...)`.

Encapsulating one re-query action in `RequeryPaymentCommand` separates retry scheduling in
the worker from the logic that executes a single status check and decides whether to call
into the payment engine.

## 2. Code before

TDD status: `UNKNOWN`. Neither `app/modules/billers/commands/requery_payment.py`, its tests,
`docs/prompt-log.md`, nor git commit history were attached. Following the
`chain-of-responsibility.md` format, no "before" version or commit hash is recorded here.

*(If `RequeryPaymentCommand` was built with TDD red/green/refactor commits, replace this
section with the pre-refactor green-commit code and branch/commit evidence matching
`state-pattern.md`.)*

## 3. AI refactor prompt and answer

- Tool: `UNKNOWN`
- Prompt: `UNKNOWN` (`docs/prompt-log.md` was not attached)
- Answer: `UNKNOWN`

See `docs/prompt-log.md` for the team AI use log.

## 4. Critique

- **Clear module boundary:** Per `docs/contracts/billers.md` Section 2.4, Person C owns
  `RequeryPaymentCommand` and the retry worker (`C8`), while Person B owns
  `PaymentService.apply_biller_result(payment_reference: str, response: BillerResponse)`.
  The command calls `apply_biller_result()` only when `response.result` is `CONFIRMED` or
  `REFUSED`, keeping row locking, ledger mutations, and notifications inside `payments`.
- **Strict `NO_ANSWER` / `NOT_FOUND` safety rule:** On Attempts 1, 2, and 3, a missing
  record (`404` / `NOT_FOUND` / `PAYMENT_NOT_RECORDED` / `AQ_ERR_NOT_FOUND`) or in-progress
  status returns `BillerResult.NO_ANSWER`, never `REFUSED`. After Attempt 3 still returns
  `NO_ANSWER`, retries stop and the payment stays in `Unknown` with funds held for nightly
  reconciliation (`D10`).
- **Batch biller exclusion:** `NETCO` has no live status endpoint
  (`NetCoAdapter.query_status()` raises `StatusQueryNotSupportedError`), so the retry worker
  and command flow must skip `NETCO` payments.
- **Relies on idempotent payment updates:** A re-query can race with a late TopUpNet webhook
  callback. Correctness depends on `PaymentService.apply_biller_result()` locking the
  payment row (`SELECT ... FOR UPDATE`) and returning without side effects when the payment
  is already terminal (`Completed`, `Failed`, or `Refunded`).
- **Implementation details unverified:** Because `app/modules/billers/commands/requery_payment.py`
  was not attached, its exact constructor parameters, execution method signature, commit
  boundaries, and whether any monetary values pass through it (which must remain `Decimal`)
  are `UNKNOWN` and should be verified directly against the file.

## 5. Final code

See `app/modules/billers/commands/requery_payment.py` (per `docs/contracts/billers.md`
Section 2.4; verify exact symbols and file presence on your branch).