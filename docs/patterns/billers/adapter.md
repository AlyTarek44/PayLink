# Pattern note: Adapter (Biller protocols)

- **Module:** billers (`app/modules/billers/adapters/base.py`, `app/modules/billers/types.py`, `app/modules/billers/errors.py`, and the concrete adapters in `app/modules/billers/adapters/`: `electroco.py`, `electroco_v2.py`, `aquaco.py`, `topupnet.py`, `netco.py`)
- **Owner:** Person C (Abdelrahman)
- **Tests:** `tests/test_billers_electroco_adapter.py` (12), `tests/test_billers_electroco_v2_adapter.py` (15), `tests/test_billers_aquaco_adapter.py` (17), `tests/test_billers_topupnet_adapter.py` (12), `tests/test_billers_netco.py` (29); counts are collected pytest cases.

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

The adapter layer was designed in from the first biller task (C4, 15 Dec), so there is no
earlier working version in the repository. This is the design it replaces, shown only to
explain the choice:

```python
# NOT in the repository: the design we did not choose
class PaymentService:
    def _send_to_biller(self, biller_code: str, payment: Payment) -> str:
        if biller_code == "ELECTROCO":
            reply = httpx.post(
                f"{ELECTROCO_URL}/electroco/v1/payments",
                json={"meter_number": meter, "amount_egp": f"{payment.amount:.2f}"},
                timeout=10,
            ).json()
            return "COMPLETED" if reply["status"] == "confirmed" else "FAILED"
        elif biller_code == "AQUACO":
            xml = f"<PayBill><AccountRef>{account}</AccountRef><PaidAmount>{payment.amount}</PaidAmount></PayBill>"
            ...  # parse ResultCode, map AQ_ERR_* codes
        elif biller_code == "TOPUPNET":
            ...  # 202 accepted, wait for a callback
```

Every new biller or API version (for example ElectroCo V2 in piasters with signed requests)
would mean editing the payment engine, and each protocol's error rules would be mixed with
payment states.

## 3. AI prompt and answer

- **Tool:** Gemini Hydrogen. Full prompts are in `docs/prompt-log.md`: "Phase 2 - C4 (adapter
  layer and ElectroCo adapter)" (15 Dec), "C5 (AquaCo mock and adapter)" (15 Dec), "C6 part B
  (TopUpNet mock and adapter)" (17 Dec) and "C10 (ElectroCo v2 adapter and mock)" (17 Dec).
- **Prompt (C4, summary):** role: a senior Python engineer who knows the Adapter and Factory
  patterns and testing HTTP clients with httpx. Context: hide every biller's protocol behind a
  `BillerAdapter` with `inquire`, `pay` and `query_status`, returning a `BillerResponse` with
  `BillerResult` `CONFIRMED`, `REFUSED`, `ACCEPTED` or `NO_ANSWER`. Rules: no answer within
  `BILLER_TIMEOUT_SECONDS` (10) is `NO_ANSWER` with `BILLER_TIMEOUT`; connection errors and
  HTTP 5xx are `NO_ANSWER`; a missing record on a re-query is `NO_ANSWER`, never `REFUSED`. No
  database, FastAPI or other PayLink module may be needed.
- **Answer (C4):** `types.py`, `errors.py`, `config.py`, `adapters/base.py`,
  `adapters/electroco.py`, `factory.py` and two test files with 21 cases. Timeouts,
  connection errors, 5xx and missing records map to `NO_ANSWER`, and money is sent as a
  2-decimal string. C5, C6 part B and C10 added the AquaCo, TopUpNet and ElectroCo V2 adapters
  behind the same interface.

## 4. Critique of the AI answers

- **Wrong (C4):** `ruff check .` failed with 4 `I001` errors (unsorted imports in
  `adapters/base.py`, `adapters/electroco.py` and both test files), which would have turned the
  CI lint job red. Fixed with `ruff check --fix .`; no logic changed.
- **Wrong (C5):** the AquaCo mock read the `SOAPAction` header with `Header(default=None)`,
  which FastAPI maps to `soap-action`, so every call returned 400. Fixed with
  `Header(default=None, alias="SOAPAction")`.
- **Risky (C6 part B, C10):** amount parsing let huge or tiny values through (`"1e30"` gave
  HTTP 500 instead of 422, `"0.001"` rounded to a 0.00 top-up), `piasters_to_egp` could raise
  `InvalidOperation` out of `inquire()` instead of `BillerUnavailableError`, and no test read
  `ELECTROCO_V2_SECRET` through `load_biller_settings()`. All found in review and fixed with
  follow-up prompts.
- **Checked by hand:** the ElectroCo adapter was run end to end against the C3 mock:
  confirmed, refused, and the 12-second timeout (`NO_ANSWER`, then `PAYMENT_PROCESSING`, then
  `CONFIRMED`).
- **Design trade-off we kept:** one `BillerAdapter` interface for every biller means the
  batch-only `NetCoAdapter` raises `InquiryNotSupportedError` and
  `StatusQueryNotSupportedError` instead of having a separate batch interface (an Interface
  Segregation trade-off). We kept one type so the factory and the payment engine treat all
  billers the same; `docs/contracts/billers.md` documents it.
- **Money and safety rules:** `Decimal` everywhere (2-decimal strings on the wire;
  `ElectroCoV2Adapter` converts to and from piasters inside the adapter), and only an
  authoritative refusal maps to `REFUSED`, so an `Unknown` payment is never refunded by
  mistake.

## 5. Final code

`app/modules/billers/adapters/base.py` (`BillerAdapter` with `inquire`, `pay`,
`query_status`), `app/modules/billers/types.py` (`BillerResult`, `BillerRequest`,
`BillerResponse`, `BillInquiry`), `app/modules/billers/errors.py`, and the concrete adapters
`electroco.py`, `electroco_v2.py`, `aquaco.py`, `topupnet.py` and `netco.py` in
`app/modules/billers/adapters/`. The ElectroCo V2 change touched only the billers module and
configuration (hard case 8 and the change request).
