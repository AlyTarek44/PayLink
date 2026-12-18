# Pattern note: Command (RequeryPaymentCommand)

- **Module:** billers (`app/modules/billers/commands/requery_payment.py`, `app/modules/billers/retry_worker.py`)
- **Owner:** Person C (Abdelrahman)
- **Tests:** `tests/test_billers_requery_worker.py` (17) and `tests/test_billers_retry_config.py` (10); counts are collected pytest cases.

## 1. Problem

When a live biller times out (`> 10s`), returns HTTP `5xx`, or misses the TopUpNet callback
window, the payment enters `Unknown` with funds still held; it is never refunded
automatically. A retry worker must re-query the biller at cumulative delays of `60s`, `300s`
and `900s` after the payment became `Unknown` (`T + 1m`, `T + 6m`, `T + 21m`), record each
result in `retry_attempt`, and pass a final outcome back to
`PaymentService.apply_biller_result(...)`.

Wrapping one re-query in `RequeryPaymentCommand` separates "when to retry" (the worker's
schedule) from "what one retry does" (ask the biller, decide, record), so each can be tested
alone with fakes.

## 2. Code before

Built test-first in task C8 (17 Dec): the prompt asked for the two test files first, to be
committed alone and run to see them fail, then the code (see `docs/prompt-log.md`). There is
no earlier working version; this is the design it replaces, shown only to explain the choice:

```python
# NOT in the repository: the design we did not choose
def retry_loop(payment_reference: str, biller_code: str) -> None:
    for delay in (60, 300, 900):
        time.sleep(delay)
        response = factory.for_biller_code(biller_code).query_status(payment_reference)
        if response.result in (BillerResult.CONFIRMED, BillerResult.REFUSED):
            payment_service.apply_biller_result(payment_reference, response)
            return
```

This blocks a thread per payment, loses every pending retry when the process restarts, and
mixes the schedule with the decision logic.

## 3. AI prompt and answer

- **Tool:** Gemini Hydrogen, prompt "Phase 2 - C8 (requery Command and retry worker)",
  17 Dec, full text in `docs/prompt-log.md`.
- **Prompt (summary):** role: a senior Python engineer who knows the Command pattern, TDD
  with pytest and dependency injection with Protocols. Rules: 3 `retry_attempt` rows with
  cumulative delays `[60, 300, 900]`; the worker takes due rows, calls
  `adapter.query_status(payment_reference)`, stores the result, and calls
  `apply_biller_result` only for `CONFIRMED` or `REFUSED`; `NETCO` gets no rows; a
  `BillerError` counts as `NO_ANSWER`. Output: the test files first, then the code.
- **Answer:** two test files first (in-memory `FakeAdapter` and `FakeRetryRepository`,
  27 cases), then `DueRetry`, the `RetryAttemptRepository` protocol, `RequeryOutcome`,
  `RequeryPaymentCommand`, `build_retry_schedule`, `RetryWorker` (`schedule`, `run_once`,
  `run_forever`), a `main()` stub, and the `config.py` change that reads the delays from the
  environment.

## 4. Critique of the AI answer

- **Accepted, then checked:** the code was rebuilt on the real `types.py`, `errors.py` and
  `adapters/base.py` and all 27 cases passed; names match the contract and class diagram.
- **Good choices kept:** `apply_biller_result` is called before the result is recorded, so a
  failed apply leaves the retry row open for the next run; `NO_ANSWER` and `ACCEPTED` are
  recorded but never applied; a `BillerError` from the adapter is recorded as `NO_ANSWER`;
  logs contain only the payment reference.
- **Incomplete in the AI answer:** `main()` was a stub and the answer had no SQL
  `RetryAttemptRepository`, so connecting the worker to the database and starting it with the
  stack is a separate step.
- **Relies on the payment engine:** a re-query can race with a late TopUpNet callback.
  `PaymentService.apply_biller_result` returns a payment that is already final
  (`Completed`, `Failed`, `Rejected`, `Refunded`) unchanged, with no wallet call, so a second
  result is harmless.
- **Batch biller:** `NETCO` has no live status query (`NetCoAdapter.query_status()` raises
  `StatusQueryNotSupportedError`), so `RetryWorker.schedule` creates no rows for it; its
  result file and reconciliation resolve it instead.

## 5. Final code

`app/modules/billers/commands/requery_payment.py` (`DueRetry`, `RetryAttemptRepository`,
`RequeryOutcome`, `RequeryPaymentCommand.execute`) and `app/modules/billers/retry_worker.py`
(`build_retry_schedule`, `RetryWorker.schedule`, `run_once`, `run_forever`).
