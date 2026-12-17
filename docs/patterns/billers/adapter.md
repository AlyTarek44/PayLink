# Pattern note: Adapter (Biller protocols)

- **Module:** billers (`app/modules/billers/adapters/base.py`, `app/modules/billers/types.py`, `app/modules/billers/errors.py`, and concrete adapters under `app/modules/billers/adapters/`: `electroco.py`, `electroco_v2.py`, `aquaco.py`, `topupnet.py`, `netco.py`)
- **Owner:** Person C (Abdelrahman)
- **Tests:** `UNKNOWN` (test files not attached; check `tests/`, e.g., `tests/test_billers_electroco_adapter.py` or `tests/test_billers_netco.py` if present; test counts `UNKNOWN`)

## 1. Problem

Each external biller speaks a different protocol, payload shape, monetary unit, and error
format:

- `ELECTROCO` (V1): synchronous REST/JSON with `meter_number` and 2-decimal `amount_egp`.
- `ELECTROCO` (V2): REST/JSON with `meter_id`, integer `amount_piasters`, and HMAC-SHA256
  signing (`X-Timestamp` and `X-Signature`).
- `AQUACO`: synchronous SOAP-style XML (`AccountRef`, `PaidAmount`, `ResultCode`), rejecting
  overpayments.
- `TOPUPNET`: asynchronous REST/JSON (`202 Accepted` plus webhook callback).
- `NETCO`: offline daily CSV batches (`netco_outgoing_YYYY-MM-DD.csv` and
  `netco_results_YYYY-MM-DD.csv`) with no live inquiry or status query.

Calling these formats directly from payment orchestration would leak wire-level details into
`PaymentService` and force changes to core payment logic whenever a biller is added or
upgraded.

## 2. Code before

TDD status: `UNKNOWN`. No git history, branch name, or pre-refactor code was attached, and
`docs/prompt-log.md` was not attached in this session. Following the
`chain-of-responsibility.md` format, no "before" version or commit hash is recorded here.

*(If any adapter was built with TDD red/green/refactor commits, replace this section with the
pre-refactor green-commit code and branch/commit evidence matching `state-pattern.md`.)*

## 3. AI refactor prompt and answer

- Tool: `UNKNOWN`
- Prompt: `UNKNOWN` (`docs/prompt-log.md` was not attached)
- Answer: `UNKNOWN`

See `docs/prompt-log.md` for the team AI use log. If there was no refactor step, note that
explicitly here as in `chain-of-responsibility.md`.

## 4. Critique

- **Single contract for callers:** `BillerAdapter` exposes `inquire(inquiry: BillInquiry) ->
  Decimal`, `pay(request: BillerRequest) -> BillerResponse`, and `query_status(reference: str)
  -> BillerResponse`, so `PaymentService` never branches on biller code or protocol.
- **Normalized outcomes and `NO_ANSWER` safety:** `BillerResponse` wraps `BillerResult`
  (`CONFIRMED`, `REFUSED`, `ACCEPTED`, `NO_ANSWER`) alongside `biller_txn_id`, `error_code`,
  and `failure_reason`. Timeouts (`> 10s`), connection errors, HTTP `5xx`, in-progress
  statuses (`processing`, `AQ_ERR_PENDING`, `pending`), and `NOT_FOUND` (`404`,
  `PAYMENT_NOT_RECORDED`, `AQ_ERR_NOT_FOUND`) on Attempts 1, 2, and 3 must map to `NO_ANSWER`
  (never auto-refunded), keeping funds held until nightly reconciliation. Only authoritative
  refusal records map to `REFUSED`.
- **`Decimal` money rules:** PayLink uses `Decimal` (`DECIMAL(19,2)` in EGP), never `float`.
  REST JSON, SOAP XML, and CSV use fixed 2-decimal strings (e.g., `"350.00"`), while
  `ElectroCoV2Adapter` isolates piaster conversion internally
  (`int((amount_egp * Decimal("100")).to_integral_value())` outbound;
  `(Decimal(amount_piasters) / Decimal("100")).quantize(Decimal("0.01"))` inbound).
- **Interface Segregation trade-off on `NETCO`:** Keeping all three methods on one
  `BillerAdapter` ABC means batch-only `NetCoAdapter` raises `InquiryNotSupportedError` and
  `StatusQueryNotSupportedError` at runtime instead of using separate live/batch interfaces.
  This trade-off is documented in `docs/contracts/billers.md` so all billers share one type.
- **Unverified concrete implementations:** Concrete adapter files (`electroco.py`,
  `electroco_v2.py`, `aquaco.py`, `topupnet.py`, `netco.py`) were not attached here, so their
  internal error handling, XML parsing, and HTTP client injection details are `UNKNOWN`.

## 5. Final code

See `app/modules/billers/adapters/base.py`, `app/modules/billers/types.py`,
`app/modules/billers/errors.py`, and the concrete adapters in `app/modules/billers/adapters/`
(`electroco.py`, `electroco_v2.py`, `aquaco.py`, `topupnet.py`, and `netco.py` once added).