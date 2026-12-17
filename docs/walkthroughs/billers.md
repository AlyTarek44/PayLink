# Biller Integration Walkthrough (`app/modules/billers/`)

One-page cheat sheet for Person C (Biller Integration). Covers ownership, file layout, core flows, hard cases, configuration, and adding a new biller live.

## 1. What this module owns (and does not own)

- **Owns:**
  - Normalized biller contract (`BillerAdapter`, `BillerRequest`, `BillInquiry`, `BillerResponse`, `BillerResult`) and biller exceptions.
  - Biller configuration (`BillerSettings`) and adapter creation (`BillerFactory`).
  - All external wire protocols: REST/JSON (`ELECTROCO` v1/v2, `TOPUPNET`), SOAP XML (`AQUACO`), and daily CSV batches (`NETCO`).
  - TopUpNet incoming webhook route and 7-step validation/deduplication (`api.py`, `callbacks.py`).
  - Retry scheduling and execution for `Unknown` payments (`RequeryPaymentCommand`, `RetryWorker`).
  - Local `mock_billers/` simulator service and `scripts/generate_settlement.py` CLI.
- **Does NOT own:**
  - Wallet holds/releases, ledger entries, fees, commissions, or fraud rules.
  - `Payment` state transitions, row locking (`SELECT ... FOR UPDATE`), or notifications—this module calls Person B's `apply_biller_result(payment_reference, response)` only when a result is `CONFIRMED` or `REFUSED`.
  - Nightly reconciliation (`D10`) or catalog rows (`biller` / `biller_service` tables).

## 2. Folder & file map

### `app/modules/billers/`
- `types.py` — `BillerResult` enum (`CONFIRMED`, `REFUSED`, `ACCEPTED`, `NO_ANSWER`) and DTOs (`BillerResponse`, `BillerRequest`, `BillInquiry`).
- `errors.py` — `BillerError` base plus `BillerInquiryRejectedError`, `BillerUnavailableError`, `InquiryNotSupportedError`, `StatusQueryNotSupportedError`, `UnknownBillerError`, `UnsupportedBillerVersionError`.
- `config.py` — `BillerSettings` frozen dataclass and `load_biller_settings()` env parser (including positive-int retry delays and finite positive timeout).
- `factory.py` — `DEFAULT_REGISTRY` and `BillerFactory` (`register`, `for_biller_code`), normalizing codes to uppercase and selecting ElectroCo v1 vs. v2.
- `api.py` — FastAPI `POST /api/v1/callbacks/topupnet` route; reads raw JSON and `X-Biller-Token`, delegates to `TopUpNetCallbackHandler` (`get_callback_handler()` raises `503` until wired).
- `callbacks.py` — `TopUpNetCallbackHandler`, `CallbackRepository` protocol, `CallbackContext`, and `CallbackOutcome` (7-step auth, schema, reference, status, `Decimal` amount, dedupe, and apply flow).
- `commands/requery_payment.py` — `RequeryPaymentCommand`, `DueRetry`, `RetryAttemptRepository` protocol, and `RequeryOutcome`.
- `retry_worker.py` — `build_retry_schedule()`, `RetryWorker` (`schedule`, `run_once`, `run_forever`), skips `NETCO`; `main()` currently raises `RuntimeError` (not yet DB-wired).
- `adapters/base.py` — `BillerAdapter` ABC (`inquire`, `pay`, `query_status`).
- `adapters/electroco.py` — ElectroCo v1 REST/JSON adapter (`meter_number`, 2-decimal `amount_egp`).
- `adapters/electroco_v2.py` — ElectroCo v2 REST/JSON adapter (`meter_id`, integer `amount_piasters`, HMAC-SHA256 `X-Signature` / `X-Timestamp`).
- `adapters/aquaco.py` — AquaCo SOAP XML adapter (`POST /aquaco/soap`, `SOAPAction`, XXE guard, `AQ_ERR_*` mapping).
- `adapters/topupnet.py` — TopUpNet async REST/JSON adapter (`202 Accepted` on `pay()`, subscriber validation on `inquire()` returning `inquiry.amount_due`).
- `adapters/netco.py` — Batch-only adapter (raises on `inquire()` and `query_status()`, queues `netco_outgoing_YYYY-MM-DD.csv`) plus `write_outgoing_batch()` and `parse_results_batch()`.

### `mock_billers/` & `scripts/` *(names verified via PowerShell; internals not re-attached)*
- `mock_billers/main.py` — Simulator service entrypoint.
- `mock_billers/store.py`, `aquaco_store.py`, `topupnet_store.py` — In-memory state stores for mock billers.
- `mock_billers/settlement.py` — Settlement CSV generation logic.
- `mock_billers/routers/electroco.py`, `electroco_v2.py`, `aquaco.py`, `topupnet.py`, `settlement.py` — FastAPI routers simulating each biller and `/mock/settlement/generate`.
- `scripts/generate_settlement.py` — CLI calling `POST {base_url}/mock/settlement/generate` (`--biller`, `--date`, `--anomalies-file`, `--base-url`, `--out-dir`) and writing UTF-8 LF CSVs.

## 3. Core flows

1. **Sync/async payment path:** `BillerFactory().for_biller_code(code)` builds the concrete `BillerAdapter` from `BillerSettings`. Callers pass `BillInquiry` / `BillerRequest` (`Decimal` amounts) and receive a normalized `BillerResponse`:
   - `CONFIRMED` -> payment `Completed` (hold captured, receipt sent).
   - `REFUSED` -> payment `Failed` -> `Refunded` (hold released, `failure_reason` sent).
   - `ACCEPTED` -> stays `SentToBiller` (funds held, awaits TopUpNet callback or NetCo result CSV).
   - `NO_ANSWER` -> moves to/stays `Unknown` (never auto-refunded; funds stay held).
2. **TopUpNet async webhook (`POST /api/v1/callbacks/topupnet`):** Runs 7 checks in strict order:
   1. `X-Biller-Token` matches expected token via `hmac.compare_digest` (`401 INVALID_CALLBACK_TOKEN`).
   2. Valid JSON dict with `payment_reference`, `status`, and non-null `amount_egp` (`400 MALFORMED_PAYLOAD`).
   3. Reference exists and belongs to `TOPUPNET` (`404 UNKNOWN_PAYMENT_REFERENCE`).
   4. `status` is `"success"` or `"failed"` (`422 INVALID_CALLBACK_STATUS`).
   5. `amount_egp` parses as positive finite `Decimal` matching stored `context.amount` (`422 INVALID_CALLBACK_AMOUNT` / `AMOUNT_MISMATCH`).
   6. Prior non-duplicate callback exists or `payment_is_final` is true -> persists with `is_duplicate=True`, returns `200 duplicate_ignored` without calling `apply_biller_result`.
   7. First valid delivery -> calls `apply_biller_result` **first**, then saves `is_duplicate=False`, returns `200 acknowledged`.
3. **Retry worker & `RequeryPaymentCommand`:** `build_retry_schedule(unknown_at, (60, 300, 900))` schedules cumulative UTC attempts at **T+1m, T+6m, T+21m** (skips `NETCO`). Each due row runs `RequeryPaymentCommand.execute()`:
   - On `BillerError` or non-final result -> records `NO_ANSWER`, `applied=False`.
   - On `CONFIRMED` or `REFUSED` -> calls `apply_biller_result` **before** `record_result` so a failed apply leaves the retry row open.
   - `RetryWorker.run_once()` logs unexpected exceptions per attempt and continues processing remaining rows.
4. **NetCo daily batch CSV (no live HTTP):**
   - `inquire()` raises `InquiryNotSupportedError`; `query_status()` raises `StatusQueryNotSupportedError`.
   - `pay()` writes/deduplicates rows in `netco_outgoing_YYYY-MM-DD.csv` (UTF-8 no BOM, LF, headers `payment_reference,account_number,amount`, sorted by `payment_reference`, 2-decimal `Decimal`) and returns `ACCEPTED`.
   - `parse_results_batch()` reads `netco_results_YYYY-MM-DD.csv` (headers `payment_reference,account_number,amount,status,biller_reference,failure_reason`): `SUCCESS` -> `CONFIRMED`, `FAILED` -> `REFUSED`, anything else (`PENDING`, `UNKNOWN`, blank) -> `NO_ANSWER`.

## 4. Hard cases & error safety

- **Hard Case 2 (Timeout -> `NO_ANSWER`, never auto-refund):** Timeouts (`> BILLER_TIMEOUT_SECONDS`), connection errors, HTTP `5xx`, invalid JSON/XML, in-progress statuses (`processing`, `AQ_ERR_PENDING`, `pending`, `PENDING`), and `404` / `NOT_FOUND` / `PAYMENT_NOT_RECORDED` / `AQ_ERR_NOT_FOUND` on re-query all return `BillerResult.NO_ANSWER`. Funds remain held across all 3 retries until nightly reconciliation.
- **Hard Case 3 (AquaCo SOAP refusal):** `POST {base_url}/aquaco/soap` with `Content-Type: text/xml; charset=utf-8` and `SOAPAction` (`"InquireWaterBill"`, `"PayWaterBill"`, `"QueryWaterPayment"`). Uses `xml.sax.saxutils.escape` on inputs and blocks `<!DOCTYPE` / `<!ENTITY` declarations (XXE defense). Maps `00` -> `CONFIRMED` (`AquaReceiptNo`); `AQ_ERR_OVERPAY`, `AQ_ERR_ACCOUNT_NOT_FOUND`, and `AQ_ERR_ACCOUNT_SUSPENDED` -> `REFUSED` with customer-readable messages; all other codes/non-200/errors -> `NO_ANSWER`.
- **Hard Case 6 (Duplicate TopUpNet callback):** Step 6 logs `is_duplicate=True` and returns `200 {"status": "duplicate_ignored", ...}` with no second `apply_biller_result()` call.
- **ElectroCo v2 (piasters & HMAC-SHA256):** Converts EGP `Decimal` <-> integer piasters (`egp_to_piasters` / `piasters_to_egp`, rejecting `bool` and non-finite `Decimal`). Serializes JSON once with `separators=(",", ":")` so signed text matches sent bytes exactly. Sends `X-Timestamp` (UTC `%Y-%m-%dT%H:%M:%SZ`) and `X-Signature` = lowercase hex `HMAC-SHA256(secret, f"{timestamp}.{raw_body}")`. **Key subtlety:** HTTP `401` (`INVALID_SIGNATURE`) returns `REFUSED` on `pay()`, but returns `NO_ANSWER` on `query_status()`.
- **`Decimal` money everywhere:** Adapters serialize EGP as fixed 2-decimal strings (`f"{amount.quantize(Decimal('0.01')):.2f}"`). Only `timeout_seconds` uses `float` (duration, not money). *Gotcha to know:* `callbacks.py`'s `_parse_positive_decimal` accepts `str | int | float` from `json.loads` and converts via `Decimal(str(raw_value))` (rejecting `bool`, `<= 0`, non-finite).

## 5. How to add a new biller in 20 minutes

1. **Create adapter:** `app/modules/billers/adapters/<biller>.py` subclassing `BillerAdapter` (`inquire`, `pay`, `query_status`). Accept injectable `client: httpx.Client | None = None`, format money with `Decimal`, map timeouts/5xx/`404` on re-query to `NO_ANSWER`.
2. **Add config (only if new env vars needed):** Add defaulted field(s) to `BillerSettings` and read them in `load_biller_settings()` inside `app/modules/billers/config.py`.
3. **Register in factory:** Add `_build_<biller>_adapter` and `"<CODE>": _build_<biller>_adapter` to `DEFAULT_REGISTRY` in `app/modules/billers/factory.py`. *(If batch-only with no status query, also add `"<CODE>"` to `_BILLERS_WITHOUT_STATUS_QUERY` in `retry_worker.py`.)*
4. **Add unit tests:** Create `tests/test_billers_<biller>.py` (unique filename across `tests/`). Use `httpx.MockTransport` or injected fake client (zero sleeps) to test `inquire`, `pay` (`CONFIRMED`/`REFUSED`/`NO_ANSWER`), `query_status` (`404` -> `NO_ANSWER`), and `BillerFactory.for_biller_code("<CODE>")`.
5. **Outside Person C's module (mention in discussion):** Inserting catalog rows (`biller` / `biller_service`) and mock router routes if needed—zero changes to `PaymentService`, `WalletService`, `Fees`, or `Notifications`.

## 6. Configuration quick reference (`app/modules/billers/config.py`)

| Env Var | Default | Notes |
| :--- | :--- | :--- |
| `BILLER_TIMEOUT_SECONDS` | `"10"` | Parsed as finite positive `float` (timeout duration, not money). |
| `ELECTROCO_BASE_URL` | `"http://mock-billers:8001"` | Stripped URL string. |
| `ELECTROCO_API_VERSION` | `"v1"` | Lowercased (`"v1"` or `"v2"`; others raise `UnsupportedBillerVersionError`). |
| `ELECTROCO_V2_SECRET` | `""` | Required when `ELECTROCO_API_VERSION=v2` (else `ValueError`). |
| `AQUACO_BASE_URL` | `"http://mock-billers:8001"` | Stripped URL string. |
| `TOPUPNET_BASE_URL` | `"http://mock-billers:8001"` | Stripped URL string. |
| `TOPUPNET_CALLBACK_URL` | `"http://api:8000/api/v1/callbacks/topupnet"` | Sent in `POST /topupnet/v1/topups`. |
| `BILLER_RETRY_DELAYS_SECONDS` | `"60,300,900"` | Comma-separated positive ints -> cumulative delays (1m, 6m, 21m). |
| `NETCO_BATCH_DIR` | `"data/netco"` | Whitespace-only falls back to `"data/netco"`. |

*Contract note:* `docs/contracts/billers.md` also names `TOPUPNET_CALLBACK_TOKEN`, `TOPUPNET_CALLBACK_TIMEOUT_SECONDS` (`300`), and `MOCK_CONTROL_HEADERS_ENABLED`, which are **not** loaded by `config.py` yet.