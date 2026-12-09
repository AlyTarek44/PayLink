# PayLink Biller Integration Contract (`docs/contracts/billers.md`)

> **Document Owner:** Abdelrahman (Biller Integration)  
> **Consumers:** Aly (Payment Engine & Fraud), Mohamed (Catalog, Notifications, Reconciliation & DevOps), Omar (Money Core & Hard Case 8)  
> **Status:** Phase 2 Contract Freeze (v1.2)

---

## 1. Purpose and Scope

This document defines the integration contracts between PayLink's Biller Integration module (`app/modules/billers/`), the external utility billers, and PayLink's internal `mock-billers` service (`mock_billers/`). It specifies wire formats, normalized domain response objects, timeout and re-query safety rules, callback validation, worker hand-offs, mock failure switches, and settlement CSV schemas so Persons A, B, C, and D can implement and test their modules independently.

### Official Requirements vs. Proposed Conventions

Every requirement in this specification is tagged to distinguish fixed course rules from team-defined API details:

* **`[Official]`**: Mandated directly by the *PayLink Year Work Project Brief* or Phase 1 design artifacts (`docs/requirements.md`, `docs/design/er-diagram.puml`, `docs/design/class-diagram.puml`, `docs/design/state-diagram.puml`, `docs/design/sequence-refund.puml`). Cannot be altered without team and TA alignment.
* **`[Proposed]`**: Team-defined HTTP paths, JSON/XML field names, status/error codes, mock control headers, and CSV columns invented to satisfy the official behaviors.

### Supported Billers Overview

| Biller Code (`biller.code`) | Biller Name | Category (`service_category`) | Protocol & Format `[Official]` | Interaction Mode `[Official]` | Target Latency `[Official]` | Live Inquiry `[Official]` | Live Status Re-query `[Proposed]` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `ELECTROCO` | ElectroCo | `ELECTRICITY` | REST / JSON over HTTP | Synchronous | `< 1s` | Yes (`meter_number`) | Yes (`GET`) |
| `AQUACO` | AquaCo | `WATER` | SOAP-style XML over HTTP | Synchronous | `2s - 4s` | Yes (`customer_number`) | Yes (`SOAP`) |
| `TOPUPNET` | TopUpNet | `MOBILE_TOP_UP` | REST / JSON over HTTP | Asynchronous (`202` + Callback) | Immediate ACK + delayed webhook | Subscriber check (`phone_number`) | Yes (`GET`) |
| `NETCO` | NetCo | `INTERNET` | CSV Batch Files | Offline Daily Batch | Next-morning result file | **No** (Unsupported) | **No** (Batch result CSV only) |

---

## 2. Common Integration Conventions and Payment Reference

### 2.1 `BillerAdapter` Interface and `BillerResponse` DTO `[Official + Proposed]`

All biller-specific protocols, field mappings, unit conversions, and signing logic are encapsulated behind `BillerAdapter` and instantiated via `BillerFactory` (`app/modules/billers/factory.py`). Shared payment orchestration (`PaymentService`) never branches on biller codes or protocol types.

* **Normalized Adapter Return Object (`BillerResponse`) `[Proposed]`:**
  Because a bare `BillerResult` enum cannot carry provider transaction IDs or customer-readable refusal reasons required by `Payment` and failure SMS notifications (`docs/design/sequence-refund.puml`), `pay()` and `query_status()` return a `BillerResponse` dataclass:
  * `result: BillerResult` — One of `CONFIRMED`, `REFUSED`, `ACCEPTED`, `NO_ANSWER` (`docs/design/class-diagram.puml`).
  * `biller_txn_id: str | None = None` — Provider's internal receipt/transaction ID when available.
  * `error_code: str | None = None` — Provider error code persisted on `biller_request.error_code` (e.g., `"AQ_ERR_OVERPAY"`, `"BILL_ALREADY_PAID"`).
  * `failure_reason: str | None = None` — Normalized, customer-readable explanation forwarded to `Payment.failure_reason` and the `PAYMENT_FAILED` SMS notification (Hard Case 3).

* **`BillerAdapter` Interface Methods:**
  * `inquire(inquiry: BillInquiry) -> Decimal`:
    * For bill-presentment billers (`ELECTROCO`, `AQUACO`), queries the biller for the open bill balance in EGP and returns it as `Decimal`.
    * For customer-chosen-amount live billers (`TOPUPNET`), validates the subscriber identifier (`phone_number`) against the biller and returns `inquiry.amount_due` (the customer's requested top-up amount, validated against `biller_service.min_amount` and `max_amount`) so `FeeService` can calculate the `1.5%` fee without reading `input_values`.
    * For batch-only billers (`NETCO`), raises `InquiryNotSupportedError` (per Phase 1 Decision #3: NetCo has no live inquiry; the customer enters the amount directly on the payment request).
  * `pay(request: BillerRequest) -> BillerResponse`: Submits a payment request to the biller (or queues it for daily batch export in `NETCO`) and returns a normalized `BillerResponse`.
  * `query_status(reference: str) -> BillerResponse`: Re-queries a live or asynchronous biller for the outcome of an `Unknown` payment. For `NETCO`, calling `query_status()` raises `StatusQueryNotSupportedError` (see Section 6.4).

* **`BillerFactory` Configuration:**
  * Maps `biller.code` (and version flags such as `ELECTROCO_API_VERSION`) from environment/application configuration to a concrete adapter class, injecting `BILLER_TIMEOUT_SECONDS` and service base URLs.
  * Adding a new biller (Hard Case 8) requires only adding a new adapter class, registering it in configuration, and inserting catalog rows—zero changes to `PaymentService`, `WalletService`, `Fees`, or `Notifications`.

### 2.2 Normalized `BillerResult` Mapping `[Official]`

Every `BillerResponse.result` maps deterministically to `PaymentState` transitions (`docs/design/state-diagram.puml`):

| `BillerResult` | Meaning | Resulting `PaymentState` Transition | Wallet and System Action |
| :--- | :--- | :--- | :--- |
| `CONFIRMED` | Biller accepted and settled the payment. | `SentToBiller` or `Unknown` -> `Completed` | Capture hold (`CHARGE`), credit `FEE_INCOME` (and agent `COMMISSION`), send receipt. |
| `REFUSED` | Biller explicitly and authoritatively rejected the payment with a persisted refusal record. | `SentToBiller` or `Unknown` -> `Failed` (-> `Refunded`) | Release hold (`RELEASE`) back to customer available balance, send failure SMS/push with `failure_reason`. |
| `ACCEPTED` | Asynchronous or batch biller accepted the request for deferred processing (`TOPUPNET` HTTP `202` or `NETCO` batch queued). | Stays in `SentToBiller` | Funds remain held; awaits callback (`TOPUPNET`) or next-morning batch result CSV (`NETCO`). |
| `NO_ANSWER` | HTTP timeout (`> 10s`), connection error, HTTP `5xx`, in-progress status, or `NOT_FOUND` during retries. | `SentToBiller` -> `Unknown` (or remains `Unknown`) | **Never auto-refunded.** Funds stay held; scheduled for status re-query retries (live/async billers) and nightly reconciliation. |

### 2.3 Timeout, Retry Schedule, and Re-query Safety Rules `[Official + Proposed]`

1. **Live Biller HTTP Timeout (`10s`):**
   * `BILLER_TIMEOUT_SECONDS = 10` (configurable). Applies to all synchronous and initial asynchronous HTTP calls (`ELECTROCO`, `AQUACO`, `TOPUPNET`). Does **not** apply to `NETCO` batch queuing.
   * If a live biller does not respond within `10` seconds, the adapter returns `BillerResponse(result=BillerResult.NO_ANSWER, error_code="BILLER_TIMEOUT", failure_reason="Biller did not respond within 10 seconds")`. The payment transitions `SentToBiller -> Unknown` and funds remain in `HELD` balance.

2. **TopUpNet Callback Wait Window (`5m` default):**
   * Per Phase 1 Decision #4 (`docs/requirements.md`), after TopUpNet returns `202 Accepted` (`BillerResult.ACCEPTED`), the payment remains in `SentToBiller` while waiting for the webhook callback.
   * If no valid callback arrives within `TOPUPNET_CALLBACK_TIMEOUT_SECONDS = 300` (`5` minutes, configurable), the timeout monitor treats it as *"No answer within the timeout"* (`docs/design/state-diagram.puml`), transitioning `SentToBiller -> Unknown` and scheduling the standard 3 re-query attempts below. (A late callback arriving while in `Unknown` is still accepted and transitions `Unknown -> Completed` or `Unknown -> Failed`.)

3. **Cumulative Re-query Retry Schedule (`1m`, `5m`, `15m`):**
   * Payments in `Unknown` for live/asynchronous billers (`ELECTROCO`, `AQUACO`, `TOPUPNET`) are re-queried via `adapter.query_status(payment_reference)` up to **3 times** using configurable cumulative inter-attempt delays `RETRY_DELAYS_SECONDS = [60, 300, 900]`:
     * **Attempt 1:** `1` minute (`60s`) after entering `Unknown` (`T + 1m`).
     * **Attempt 2:** `5` minutes (`300s`) after Attempt 1 (`T + 6m`).
     * **Attempt 3:** `15` minutes (`900s`) after Attempt 2 (`T + 21m`).
   * Each attempt is recorded in `retry_attempt` (`attempt_number` `1..3`).

4. **Strict Safety Rule on `NOT_FOUND` vs. `REFUSED` (No Automatic Refund from `Unknown`):**
   * Per Section 2.5 of the brief and Phase 1 Decision #7 (`docs/requirements.md`), **an `Unknown` payment is never refunded automatically**, and a missing record (`404` / `NOT_FOUND` / `AQ_ERR_NOT_FOUND`) on **any** of the 3 re-query attempts is **not** proof that the biller never received the payment (e.g., due to upstream queue delays or read-replica lag).
   * **`NOT_FOUND` on Attempts 1, 2, and 3 -> `BillerResult.NO_ANSWER`:** The payment stays in `Unknown` with funds held. After Attempt 3 still returns `NO_ANSWER`, retries stop and the payment waits in `Unknown` for **nightly reconciliation** (`D10`), which resolves missing payments to `Failed -> Refunded` once confirmed absent from the biller's daily settlement file (`US-26`).
   * **Authoritative Refusal on Attempts 1, 2, or 3 -> `BillerResult.REFUSED`:** Only when the biller returns an explicit, persisted business rejection record for `payment_reference` (such as `status = "refused"` with `BILL_ALREADY_PAID` or `AQ_ERR_OVERPAY`) does `query_status()` return `BillerResult.REFUSED`, transitioning `Unknown -> Failed -> Refunded`.

### 2.4 Module Hand-off: Retry Worker and `apply_biller_result()` `[Official + Proposed]`

To prevent ambiguity between Person B (Payment Engine) and Person C (Biller Integration):

* **Person C (`app/modules/billers/`) owns:**
  * `RequeryPaymentCommand` (`app/modules/billers/commands/requery_payment.py`) and the retry worker entry point (`C8`), which polls due `retry_attempt` rows (`scheduled_at <= now()` and `result IS NULL`), invokes `adapter.query_status(reference)`, updates `retry_attempt.result`, and—whenever `response.result` is `CONFIRMED` or `REFUSED`—calls Person B's `apply_biller_result()`.
  * The TopUpNet webhook endpoint (`POST /api/v1/callbacks/topupnet`, `C6`), which validates and deduplicates callbacks in `biller_callback` and calls `apply_biller_result()` on the first valid delivery.
* **Person B (`app/modules/payments/`) owns:**
  * `PaymentService.apply_biller_result(payment_reference: str, response: BillerResponse) -> Payment` (defined in `docs/contracts/payments.md`).
  * This method is **idempotent**: it locks the `payment` row (`SELECT ... FOR UPDATE`), returns immediately without side effects if `payment.state` is already terminal (`Completed`, `Failed`, or `Refunded`), and otherwise transitions `SentToBiller` / `Unknown` -> `Completed` (capturing hold, crediting fee/commission, emitting `PAYMENT_COMPLETED`) or `Failed` -> `Refunded` (releasing hold with `response.failure_reason`, emitting `PAYMENT_FAILED`).

### 2.5 Monetary Formatting `[Official]`

* PayLink stores all monetary values as `DECIMAL(19,2)` in EGP and uses Python `Decimal` in domain logic—never floating-point (`float`).
* In REST JSON, SOAP XML, and CSV contracts, EGP amounts are serialized as fixed 2-decimal strings (e.g., `"350.00"`), except in ElectroCo V2 where the adapter converts to and from integer piasters internally (see Section 9).

### 2.6 Payment Reference vs. Idempotency Key `[Official + Proposed]`

PayLink strictly separates client request deduplication from external biller transaction tracking:

| Identifier | DB Column(s) | Format `[Proposed]` | Scope and Lifecycle |
| :--- | :--- | :--- | :--- |
| **Payment Reference** | `payment.reference`, `biller_request.reference`, `settlement_record.reference` | `PAY-YYYY-NNNNNN` (e.g., `PAY-2026-000001`), max 64 chars | Generated once by PayLink when a `Payment` record is created (`Initiated`). **Reused unchanged** across: (1) the initial `pay()` call to the biller, (2) all `query_status()` retry attempts (`1m`, `5m`, `15m`), (3) incoming asynchronous callbacks (`TOPUPNET`), (4) batch CSV rows (`NETCO`), and (5) nightly `settlement_record` matching. |
| **Idempotency Key** | `idempotency_record.idempotency_key` | Client-supplied UUID or string (max 64 chars) via `Idempotency-Key` HTTP header | Sent by the mobile app or agent terminal to PayLink (`POST /api/v1/payments`) to prevent duplicate payment creation (Hard Case 1). **Never sent to external billers.** |

---

## 3. ElectroCo V1 Contract

* **Biller Code:** `ELECTROCO` (`ServiceCategory.ELECTRICITY`) `[Official]`
* **Base URL (`mock-billers`):** `http://mock-billers:8001/electroco/v1` `[Proposed]`
* **Protocol and Behavior:** REST over HTTP, `Content-Type: application/json`, responds in `< 1s` (`200ms` simulated default), confirms payments immediately `[Official]`.
* **Catalog Input Field:** `meter_number` (`FieldType.METER_NUMBER`, required) `[Official]`.

### 3.1 ElectroCo V1 – Bill Inquiry `[Proposed]`

* **Endpoint:** `POST /electroco/v1/inquiries`
* **Request:**

```json
{
  "meter_number": "123456789"
}
```

* **Success Response (`200 OK`):**

```json
{
  "status": "success",
  "meter_number": "123456789",
  "amount_egp": "350.00",
  "currency": "EGP"
}
```

* **Error Response – Meter Not Found (`404 Not Found`):**

```json
{
  "status": "error",
  "error_code": "METER_NOT_FOUND",
  "message": "No active electricity account found for meter 999999999"
}
```

### 3.2 ElectroCo V1 – Bill Payment `[Proposed]`

* **Endpoint:** `POST /electroco/v1/payments`
* **Request:**

```json
{
  "payment_reference": "PAY-2026-000001",
  "meter_number": "123456789",
  "amount_egp": "350.00",
  "currency": "EGP"
}
```

* **Success Response (`200 OK` -> `BillerResult.CONFIRMED`):**

```json
{
  "status": "confirmed",
  "payment_reference": "PAY-2026-000001",
  "biller_txn_id": "EC-20261210-88412",
  "meter_number": "123456789",
  "amount_egp": "350.00",
  "currency": "EGP",
  "confirmed_at": "2026-12-10T10:15:30Z"
}
```

* **Refusal Response (`422 Unprocessable Entity` -> `BillerResult.REFUSED`):**

```json
{
  "status": "refused",
  "payment_reference": "PAY-2026-000001",
  "error_code": "BILL_ALREADY_PAID",
  "message": "Invoice for meter 123456789 has already been settled"
}
```

### 3.3 ElectroCo V1 – Payment Status Re-query `[Proposed]`

Used when the initial `POST /electroco/v1/payments` times out (`> 10s`, Hard Case 2) and the payment enters `Unknown`.

* **Endpoint:** `GET /electroco/v1/payments/{payment_reference}`
* **Confirmed Response (`200 OK` -> `BillerResult.CONFIRMED`):**

```json
{
  "status": "confirmed",
  "payment_reference": "PAY-2026-000001",
  "biller_txn_id": "EC-20261210-88412",
  "amount_egp": "350.00",
  "currency": "EGP",
  "confirmed_at": "2026-12-10T10:15:42Z"
}
```

* **Authoritatively Refused Response (`200 OK` or `422 Unprocessable Entity` -> `BillerResult.REFUSED`):**

```json
{
  "status": "refused",
  "payment_reference": "PAY-2026-000001",
  "error_code": "BILL_ALREADY_PAID",
  "message": "Payment was rejected by ElectroCo billing engine"
}
```

* **Not Found Response (`404 Not Found` -> `BillerResult.NO_ANSWER`):**

```json
{
  "status": "not_found",
  "payment_reference": "PAY-2026-000001",
  "error_code": "PAYMENT_NOT_RECORDED",
  "message": "No payment recorded for reference PAY-2026-000001"
}
```

### 3.4 ElectroCo V1 Error and Status Mapping `[Proposed]`

| HTTP Status | `status` / `error_code` | `BillerResult` | `failure_reason` & Handling |
| :--- | :--- | :--- | :--- |
| `200` | `status = "confirmed"` | `CONFIRMED` | None; payment transitions to `Completed`. |
| `200` / `400` / `422` | `status = "refused"` (`METER_NOT_FOUND`, `BILL_ALREADY_PAID`, `INVALID_AMOUNT`) | `REFUSED` | Propagates `message` as `failure_reason`; transitions to `Failed` -> `Refunded`. |
| `200` (on `GET` re-query) | `status = "processing"` | `NO_ANSWER` | Still processing; stays in `Unknown`. |
| `404` (on `GET` re-query) | `status = "not_found"` (`PAYMENT_NOT_RECORDED`) | `NO_ANSWER` | Stays in `Unknown` with funds held across all 3 retries; resolved only by nightly reconciliation (Section 2.3). |
| `500` / `502` / `503` / Timeout (`> 10s`) | `INTERNAL_ERROR` or socket timeout | `NO_ANSWER` | Transitions to `Unknown`; retried at `1m`, `5m`, `15m`. |

---

## 4. AquaCo Contract

* **Biller Code:** `AQUACO` (`ServiceCategory.WATER`) `[Official]`
* **Endpoint (`mock-billers`):** `POST http://mock-billers:8001/aquaco/soap` `[Proposed]`
* **Protocol and Behavior:** SOAP-style XML over HTTP (`Content-Type: text/xml; charset=utf-8`), simulated latency `2s - 4s` (`2.5s` default), uses distinct XML element names and error codes, and **rejects payments where the paid amount exceeds the open bill amount** `[Official]`.
* **Catalog Input Field:** `customer_number` (`FieldType.CUSTOMER_NUMBER`, required; mapped to `<aq:AccountRef>` in XML) `[Official + Proposed]`.

### 4.1 AquaCo – Bill Inquiry (`InquireWaterBill`) `[Proposed]`

* **HTTP Headers:** `Content-Type: text/xml; charset=utf-8`, `SOAPAction: "InquireWaterBill"`
* **Request XML:**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="[http://schemas.xmlsoap.org/soap/envelope/](http://schemas.xmlsoap.org/soap/envelope/)" xmlns:aq="[http://aquaco.eg/billing](http://aquaco.eg/billing)">
  <soap:Body>
    <aq:InquireWaterBillRequest>
      <aq:AccountRef>WTR-440192</aq:AccountRef>
    </aq:InquireWaterBillRequest>
  </soap:Body>
</soap:Envelope>
```

* **Success Response XML (`200 OK`):**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="[http://schemas.xmlsoap.org/soap/envelope/](http://schemas.xmlsoap.org/soap/envelope/)" xmlns:aq="[http://aquaco.eg/billing](http://aquaco.eg/billing)">
  <soap:Body>
    <aq:InquireWaterBillResponse>
      <aq:ResultCode>00</aq:ResultCode>
      <aq:AccountRef>WTR-440192</aq:AccountRef>
      <aq:OutstandingBalance>200.00</aq:OutstandingBalance>
      <aq:CurrencyCode>EGP</aq:CurrencyCode>
    </aq:InquireWaterBillResponse>
  </soap:Body>
</soap:Envelope>
```

### 4.2 AquaCo – Bill Payment (`PayWaterBill`) `[Proposed]`

* **HTTP Headers:** `Content-Type: text/xml; charset=utf-8`, `SOAPAction: "PayWaterBill"`
* **Request XML:**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="[http://schemas.xmlsoap.org/soap/envelope/](http://schemas.xmlsoap.org/soap/envelope/)" xmlns:aq="[http://aquaco.eg/billing](http://aquaco.eg/billing)">
  <soap:Body>
    <aq:PayWaterBillRequest>
      <aq:ExternalRef>PAY-2026-000002</aq:ExternalRef>
      <aq:AccountRef>WTR-440192</aq:AccountRef>
      <aq:PaidAmount>200.00</aq:PaidAmount>
      <aq:CurrencyCode>EGP</aq:CurrencyCode>
    </aq:PayWaterBillRequest>
  </soap:Body>
</soap:Envelope>
```

* **Success Response XML (`200 OK` -> `BillerResult.CONFIRMED`):**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="[http://schemas.xmlsoap.org/soap/envelope/](http://schemas.xmlsoap.org/soap/envelope/)" xmlns:aq="[http://aquaco.eg/billing](http://aquaco.eg/billing)">
  <soap:Body>
    <aq:PayWaterBillResponse>
      <aq:ResultCode>00</aq:ResultCode>
      <aq:ExternalRef>PAY-2026-000002</aq:ExternalRef>
      <aq:AquaReceiptNo>AQ-991044</aq:AquaReceiptNo>
      <aq:StatusText>SETTLED</aq:StatusText>
    </aq:PayWaterBillResponse>
  </soap:Body>
</soap:Envelope>
```

* **Refusal Response XML – Overpayment (`200 OK` business fault -> `BillerResult.REFUSED`, Hard Case 3):**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="[http://schemas.xmlsoap.org/soap/envelope/](http://schemas.xmlsoap.org/soap/envelope/)" xmlns:aq="[http://aquaco.eg/billing](http://aquaco.eg/billing)">
  <soap:Body>
    <aq:PayWaterBillResponse>
      <aq:ResultCode>AQ_ERR_OVERPAY</aq:ResultCode>
      <aq:ExternalRef>PAY-2026-000002</aq:ExternalRef>
      <aq:FailureDetail>Paid amount 250.00 EGP exceeds open bill balance 200.00 EGP</aq:FailureDetail>
    </aq:PayWaterBillResponse>
  </soap:Body>
</soap:Envelope>
```

### 4.3 AquaCo – Payment Status Re-query (`QueryWaterPayment`) `[Proposed]`

* **HTTP Headers:** `Content-Type: text/xml; charset=utf-8`, `SOAPAction: "QueryWaterPayment"`
* **Request XML:**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<soap:Envelope xmlns:soap="[http://schemas.xmlsoap.org/soap/envelope/](http://schemas.xmlsoap.org/soap/envelope/)" xmlns:aq="[http://aquaco.eg/billing](http://aquaco.eg/billing)">
  <soap:Body>
    <aq:QueryWaterPaymentRequest>
      <aq:ExternalRef>PAY-2026-000002</aq:ExternalRef>
    </aq:QueryWaterPaymentRequest>
  </soap:Body>
</soap:Envelope>
```

* **Response XML (`200 OK`):** Returns `<aq:PayWaterBillResponse>` with `<aq:ResultCode>00</aq:ResultCode>` (`CONFIRMED`), an authoritative rejection code such as `<aq:ResultCode>AQ_ERR_OVERPAY</aq:ResultCode>` (`REFUSED`), `<aq:ResultCode>AQ_ERR_PENDING</aq:ResultCode>` (`NO_ANSWER`), or `<aq:ResultCode>AQ_ERR_NOT_FOUND</aq:ResultCode>` (`NO_ANSWER` until nightly reconciliation).

### 4.4 AquaCo Error Code Mapping `[Proposed]`

| `<aq:ResultCode>` | Meaning | `BillerResult` | `failure_reason` Propagated to `Payment` / SMS |
| :--- | :--- | :--- | :--- |
| `00` | Payment settled | `CONFIRMED` | None |
| `AQ_ERR_OVERPAY` | Paid amount exceeds bill due `[Official]` | `REFUSED` | `"AquaCo refused payment: amount exceeds bill balance"` |
| `AQ_ERR_ACCOUNT_NOT_FOUND` | Unknown `<aq:AccountRef>` | `REFUSED` | `"AquaCo refused payment: invalid customer account number"` |
| `AQ_ERR_ACCOUNT_SUSPENDED` | Water meter/account disconnected | `REFUSED` | `"AquaCo refused payment: customer account is suspended"` |
| `AQ_ERR_PENDING` | Transaction still queued in AquaCo billing core | `NO_ANSWER` | Remains in `Unknown` for next re-query attempt. |
| `AQ_ERR_NOT_FOUND` | Payment reference not found during re-query | `NO_ANSWER` | Remains in `Unknown` with funds held until nightly reconciliation (Section 2.3). |
| `AQ_ERR_SYS_BUSY` / HTTP `5xx` / Timeout | Transient SOAP server failure or `> 10s` timeout | `NO_ANSWER` | Transitions to `Unknown`. |

---

## 5. TopUpNet Contract and Callbacks

* **Biller Code:** `TOPUPNET` (`ServiceCategory.MOBILE_TOP_UP`) `[Official]`
* **Base URL (`mock-billers`):** `http://mock-billers:8001/topupnet/v1` `[Proposed]`
* **Protocol and Behavior:** REST over HTTP, `Content-Type: application/json`, **asynchronous**. Initially responds `"accepted"`, then sends an HTTP `POST` callback to PayLink's callback URL seconds or minutes later with `"success"` or `"failed"` `[Official]`.
* **Catalog Input Field:** `phone_number` (`FieldType.PHONE_NUMBER`, required) `[Official]`.

### 5.1 TopUpNet – Subscriber Check / Inquiry `[Proposed]`

Mobile top-ups use a customer-chosen amount stored on `BillInquiry.amount_due` (validated against `biller_service.min_amount` and `max_amount`, `5.00` to `10,000.00 EGP`). `TopUpNetAdapter.inquire(inquiry)` verifies that `phone_number` is active on TopUpNet and returns `inquiry.amount_due` so `FeeService` can calculate the `1.5%` service fee (`minimum 1.00 EGP`).

* **Endpoint:** `POST /topupnet/v1/inquiries`
* **Request:**

```json
{
  "phone_number": "01012345678"
}
```

* **Success Response (`200 OK`):**

```json
{
  "status": "active",
  "phone_number": "01012345678",
  "operator": "TopUpNet-EG",
  "currency": "EGP"
}
```

* **Error Response – Unregistered Phone (`404 Not Found`):**

```json
{
  "status": "error",
  "error_code": "INVALID_MSISDN",
  "message": "Subscriber phone number is not registered on TopUpNet"
}
```

### 5.2 TopUpNet – Asynchronous Top-Up Request `[Proposed]`

* **Endpoint:** `POST /topupnet/v1/topups`
* **Request:**

```json
{
  "payment_reference": "PAY-2026-000003",
  "phone_number": "01012345678",
  "amount_egp": "100.00",
  "currency": "EGP",
  "callback_url": "http://api:8000/api/v1/callbacks/topupnet"
}
```

* **Initial Acknowledgment Response (`202 Accepted` -> `BillerResult.ACCEPTED`):**

```json
{
  "status": "accepted",
  "payment_reference": "PAY-2026-000003",
  "biller_txn_id": "TUN-7749201",
  "message": "Top-up queued for asynchronous execution"
}
```

* **Immediate Synchronous Refusal (`422 Unprocessable Entity` -> `BillerResult.REFUSED`):**

```json
{
  "status": "failed",
  "payment_reference": "PAY-2026-000003",
  "error_code": "INVALID_MSISDN",
  "message": "Subscriber phone number is not registered on TopUpNet"
}
```

### 5.3 TopUpNet – Incoming Callback Webhook (PayLink Endpoint) `[Proposed]`

* **PayLink Endpoint:** `POST /api/v1/callbacks/topupnet`
* **Authentication Header:** `X-Biller-Token: <TOPUPNET_CALLBACK_TOKEN>`
* **Valid Callback Payload – Success (`status = "success"` -> `BillerResult.CONFIRMED`):**

```json
{
  "payment_reference": "PAY-2026-000003",
  "biller_txn_id": "TUN-7749201",
  "status": "success",
  "amount_egp": "100.00",
  "reason": null,
  "processed_at": "2026-12-10T10:17:05Z"
}
```

* **Valid Callback Payload – Failure (`status = "failed"` -> `BillerResult.REFUSED`):**

```json
{
  "payment_reference": "PAY-2026-000003",
  "biller_txn_id": "TUN-7749201",
  "status": "failed",
  "amount_egp": "100.00",
  "reason": "SUBSCRIBER_BARRED",
  "processed_at": "2026-12-10T10:17:05Z"
}
```

* **PayLink Webhook Response – First Valid Delivery (`200 OK`):**

```json
{
  "status": "acknowledged",
  "payment_reference": "PAY-2026-000003"
}
```

* **PayLink Webhook Response – Duplicate Delivery (`200 OK`, Hard Case 6):**

```json
{
  "status": "duplicate_ignored",
  "payment_reference": "PAY-2026-000003"
}
```

### 5.4 Callback Validation, Error Handling, and Duplicate Idempotency `[Official + Proposed]`

Every request to `POST /api/v1/callbacks/topupnet` is validated in strict order before any database state transition or ledger mutation occurs:

| Step | Condition / Defect | HTTP Response | `biller_callback` Persistence | Payment State and Wallet Impact |
| :--- | :--- | :--- | :--- | :--- |
| **1. Authentication** | Missing or invalid `X-Biller-Token` header | `401 Unauthorized` (`INVALID_CALLBACK_TOKEN`) | Not persisted | No state change; funds remain held. |
| **2. Schema / JSON** | Malformed JSON body or missing required fields (`payment_reference`, `status`, `amount_egp`) | `400 Bad Request` (`MALFORMED_PAYLOAD`) | Not persisted | No state change; funds remain held. |
| **3. Reference Lookup** | `payment_reference` does not exist in `biller_request` or does not belong to `TOPUPNET` | `404 Not Found` (`UNKNOWN_PAYMENT_REFERENCE`) | Not persisted (`biller_request_id` FK cannot be resolved) | Logged as an integration warning; no payment affected. |
| **4. Status Validation** | `status` is not one of the terminal values `"success"` or `"failed"` (e.g., `"pending"` or an unrecognized value) | `422 Unprocessable Entity` (`INVALID_CALLBACK_STATUS`) | Not persisted | Rejected without transitioning payment state; funds remain held. |
| **5. Amount Validation** | `amount_egp` is non-numeric, `<= 0`, or does **not** equal `payment.amount` | `422 Unprocessable Entity` (`INVALID_CALLBACK_AMOUNT` or `AMOUNT_MISMATCH`) | Not persisted | **Critical safety hold:** Payment is neither completed nor auto-refunded; remains in `SentToBiller` / `Unknown` with funds held and flagged for support/reconciliation review. |
| **6. Duplicate Check (Hard Case 6)** | Valid payload, but a row with `is_duplicate = false` already exists for `biller_request_id` (or payment is already in final state `Completed`, `Failed`, or `Refunded`) | `200 OK` (`duplicate_ignored`) | Persisted with `is_duplicate = true` | `apply_biller_result()` is **not** called; zero duplicate charges, releases, or notifications. |
| **7. Valid First Callback** | All checks pass and no prior non-duplicate callback exists | `200 OK` (`acknowledged`) | Persisted with `is_duplicate = false` | Calls `apply_biller_result(payment_reference, response)` (`"success"` -> `CONFIRMED` -> `Completed`; `"failed"` -> `REFUSED` -> `Failed` -> `Refunded`). |

### 5.5 TopUpNet – Payment Status Re-query `[Proposed]`

Used only if a `TOPUPNET` payment transitions to `Unknown` after exceeding `TOPUPNET_CALLBACK_TIMEOUT_SECONDS` (`5` minutes without a callback) or after an initial HTTP timeout.

* **Endpoint:** `GET /topupnet/v1/topups/{payment_reference}`
* **Response (`200 OK`):**
  * `"status": "pending"` -> `BillerResult.NO_ANSWER` (remains `Unknown`).
  * `"status": "success"` -> `BillerResult.CONFIRMED`.
  * `"status": "failed"` -> `BillerResult.REFUSED` (only when TopUpNet has a finalized failure record).
* **Response (`404 Not Found`):** Maps to `BillerResult.NO_ANSWER` (remains `Unknown` with funds held until nightly reconciliation; see Section 2.3).

---

## 6. NetCo Batch CSV Contract

* **Biller Code:** `NETCO` (`ServiceCategory.INTERNET`) `[Official]`
* **Catalog Input Field:** `customer_number` (`FieldType.CUSTOMER_NUMBER`, required; exported as `account_number` in CSV) `[Official + Proposed]`.

### 6.1 Architectural Distinction: Batch vs. Real-Time/Async Billers `[Official]`

Unlike `ELECTROCO`, `AQUACO`, and `TOPUPNET`, NetCo operates exclusively via **offline daily CSV file exchange**:

| Dimension | Live / Async HTTP Billers (`ELECTROCO`, `AQUACO`, `TOPUPNET`) | Batch CSV Biller (`NETCO`) |
| :--- | :--- | :--- |
| **Bill Inquiry (`inquire()`)** | Supported over HTTP before payment. | **Not supported.** `NetCoAdapter.inquire()` raises `InquiryNotSupportedError`; customer enters the payment amount directly on the quote/payment request (`BillInquiry.amount_due`) so `FeeService` computes the tiered fee (`2` or `4 EGP`). |
| **Payment Execution (`pay()`)** | Real-time HTTP `POST` with `10s` socket timeout. | Appends/writes payment record to the daily outgoing batch CSV (`netco_outgoing_YYYY-MM-DD.csv`) and returns `BillerResponse(result=BillerResult.ACCEPTED)`. |
| **`10s` Timeout & Re-query Loop** | Applies to HTTP calls; timeout -> `Unknown` -> `1m`/`5m`/`15m` `query_status()` retries. | **Does not apply.** Payment remains in `SentToBiller` with funds held until next morning's batch result file is ingested. |
| **Final Status Resolution** | Immediate (`ELECTROCO`, `AQUACO`), webhook (`TOPUPNET`), or HTTP `query_status()`. | **Incoming batch result CSV** (`netco_results_YYYY-MM-DD.csv`) ingested the next morning. |

### 6.2 Outgoing Payment Batch CSV (`netco_outgoing_YYYY-MM-DD.csv`) `[Official + Proposed]`

Generated once per day (or flushed on demand via batch export script/mock endpoint) containing all `NETCO` payments in `SentToBiller` for that business date.

* **Encoding and Delimiter:** UTF-8 (no BOM), LF (`\n`) line endings, comma-separated (`,`), header row required.
* **Columns:**
  1. `payment_reference`: PayLink unique payment reference (`PAY-YYYY-NNNNNN`).
  2. `account_number`: Customer's NetCo internet subscriber ID.
  3. `amount`: Bill payment amount in EGP (`DECIMAL(19,2)`, excluding PayLink service fee).
* **Example CSV:**

```csv
payment_reference,account_number,amount
PAY-2026-000001,NET12345,350.00
PAY-2026-000002,NET67890,500.00
```

### 6.3 Incoming Result CSV (`netco_results_YYYY-MM-DD.csv`) `[Proposed]`

Delivered by NetCo the following morning and ingested by PayLink to finalize `SentToBiller` payments via `apply_biller_result()`.

* **Columns:**
  1. `payment_reference`: Matches `payment.reference` from the outgoing batch.
  2. `account_number`: Customer's NetCo subscriber ID.
  3. `amount`: Processed amount in EGP (`DECIMAL(19,2)`).
  4. `status`: `SUCCESS` (-> `BillerResult.CONFIRMED`) or `FAILED` (-> `BillerResult.REFUSED`).
  5. `biller_reference`: NetCo's internal receipt ID (empty when `FAILED`).
  6. `failure_reason`: Error description when `status = FAILED` (empty when `SUCCESS`).
* **Example CSV:**

```csv
payment_reference,account_number,amount,status,biller_reference,failure_reason
PAY-2026-000001,NET12345,350.00,SUCCESS,NC-882019,
PAY-2026-000002,NET67890,500.00,FAILED,,SUBSCRIBER_ACCOUNT_CLOSED
```

### 6.4 NetCo Status Resolution and `query_status()` Behavior `[Official + Proposed]`

* **No Live Status Queries:** NetCo provides no real-time HTTP status endpoint. Accordingly, `NetCoAdapter.query_status(reference)` explicitly raises `StatusQueryNotSupportedError`, and the `Unknown`-payment re-query worker (`1m`/`5m`/`15m` schedule) skips `NETCO` payments.
* **Batch File Resolution:** Every `NETCO` payment transitions from `FundsHeld` -> `SentToBiller` when queued in the outgoing batch file and stays in `SentToBiller` (with funds held) until PayLink's batch ingestion job processes `netco_results_YYYY-MM-DD.csv` the next morning:
  * Rows with `status = SUCCESS` (and matching `amount`) invoke `apply_biller_result(reference, BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id=biller_reference))` -> `Completed`.
  * Rows with `status = FAILED` invoke `apply_biller_result(reference, BillerResponse(result=BillerResult.REFUSED, error_code=failure_reason, failure_reason=f"NetCo refused payment: {failure_reason}"))` -> `Failed` -> `Refunded`.

---

## 7. Mock Control Switches

The `mock-billers` service (`http://mock-billers:8001`) provides deterministic, stateless control mechanisms so automated tests (`pytest`) and manual demos can reproduce hard cases without restarting containers `[Proposed]`.

### 7.1 HTTP Request Headers (Recommended for Automated Tests) `[Proposed]`

Tests can pass custom headers (forwarded by the adapter when `MOCK_CONTROL_HEADERS_ENABLED=true`) to force specific behaviors per request:

| Header Name | Example Value | Target Biller(s) | Deterministic Mock Behavior | Hard Case Covered |
| :--- | :--- | :--- | :--- | :--- |
| `X-Mock-Delay-Ms` | `12000` | `ELECTROCO` (or any live biller) | Sleeps `12000ms` before replying, exceeding PayLink's `10s` timeout so the adapter returns `NO_ANSWER` -> `Unknown` while keeping funds held. | **Hard Case 2** |
| `X-Mock-Outcome` | `REFUSE` | `AQUACO`, `ELECTROCO`, `TOPUPNET` | Forces an immediate business refusal (`AQ_ERR_OVERPAY` on AquaCo, `BILL_ALREADY_PAID` on ElectroCo) -> `REFUSED` -> `Failed` -> hold released and SMS sent. | **Hard Case 3** |
| `X-Mock-Error-Code` | `AQ_ERR_OVERPAY` | `AQUACO` | Overrides the specific refusal error code returned when `X-Mock-Outcome: REFUSE` is set. | **Hard Case 3** |
| `X-Mock-Callback-Count` | `2` | `TOPUPNET` | Causes `mock-billers` to send the asynchronous `"success"` webhook callback **twice** (`200ms` apart) to `callback_url`. | **Hard Case 6** |
| `X-Mock-Callback-Outcome` | `failed` | `TOPUPNET` | Forces the asynchronous webhook callback to send `"status": "failed"` instead of `"success"`. | Async failure test |

### 7.2 Deterministic Magic Input Values (Fallback for Manual API / Demo Calls) `[Proposed]`

When custom headers are inconvenient (e.g., testing directly through PayLink's public `POST /api/v1/payments` endpoint), `mock-billers` inspects the account, meter, or phone identifier:

| Biller | Magic Input Value | Simulated Behavior | Hard Case Covered |
| :--- | :--- | :--- | :--- |
| `ELECTROCO` | `meter_number = "000000012"` | Delays payment response by **12 seconds** (`> 10s` timeout), then records confirmation internally so a later `query_status()` can resolve it. | **Hard Case 2** |
| `ELECTROCO` | `meter_number = "000000422"` | Refuses payment immediately with `BILL_ALREADY_PAID`. | Refusal test |
| `AQUACO` | `customer_number = "AQ-FAIL-001"` OR `amount > 200.00` (on default meter `WTR-440192`) | Refuses payment with SOAP `<aq:ResultCode>AQ_ERR_OVERPAY</aq:ResultCode>`. | **Hard Case 3** |
| `TOPUPNET` | `phone_number = "01000000002"` | Sends `202 Accepted`, then fires the `"success"` callback **twice** to `callback_url`. | **Hard Case 6** |
| `TOPUPNET` | `phone_number = "01000000099"` | Sends `202 Accepted`, then fires a `"failed"` callback (`SUBSCRIBER_BARRED`). | Async refusal test |

### 7.3 Mock Control Endpoints `[Proposed]`

For multi-step integration tests (such as simulating a biller outage in NFR-3 or changing responses between `pay()` and `query_status()`):

* **Configure Mock State:** `POST http://mock-billers:8001/mock/control`

```json
{
  "biller_code": "ELECTROCO",
  "mode": "TIMEOUT_ONCE_THEN_CONFIRM",
  "delay_ms": 12000
}
```

* **Reset Mock State:** `POST http://mock-billers:8001/mock/reset` (restores all billers to default healthy behavior between test cases).

---

## 8. Settlement CSV Format

Each biller produces a daily settlement CSV listing all payments that biller considers settled for a given business date (`settlement_file` and `settlement_record` in `docs/design/er-diagram.puml`). Person C's settlement generator (`C7`) produces these files from `mock-billers` transaction logs, and Person D's reconciliation module (`D10`) parses and compares them against PayLink's `payment` records.

### 8.1 File Naming and Schema `[Proposed]`

* **Filename Convention:** `settlement_{biller_code_lower}_{YYYY-MM-DD}.csv` (e.g., `settlement_electroco_2026-12-10.csv`).
* **Encoding and Delimiter:** UTF-8 (no BOM), LF (`\n`) line endings, comma-separated (`,`), header row required.
* **Columns:**
  1. `payment_reference` *(required)*: Matches `payment.reference` (`PAY-YYYY-NNNNNN`).
  2. `amount` *(required)*: Settled bill amount in EGP (`DECIMAL(19,2)`, excluding PayLink service fee).
  3. `biller_reference` *(optional metadata)*: Biller's internal transaction or receipt ID.
  4. `settled_at` *(optional metadata)*: ISO-8601 UTC timestamp when the biller settled the transaction.

### 8.2 Example Settlement CSV `[Proposed]`

```csv
payment_reference,amount,biller_reference,settled_at
PAY-2026-000001,350.00,EC-20261210-88412,2026-12-10T10:15:30Z
PAY-2026-000004,125.50,EC-20261210-88419,2026-12-10T11:02:14Z
```

### 8.3 Injecting Reconciliation Discrepancies (Amount Mismatch and Hard Case 7) `[Proposed]`

The settlement generator (`POST http://mock-billers:8001/mock/settlement/generate` and CLI script `scripts/generate_settlement.py`) accepts optional anomaly parameters to deterministically test all four `DifferenceType` values in `docs/design/class-diagram.puml`:

* **Endpoint:** `POST http://mock-billers:8001/mock/settlement/generate`
* **Request Example (Injecting `AMOUNT_MISMATCH` and `FAILED_BUT_IN_FILE`):**

```json
{
  "biller_code": "ELECTROCO",
  "business_date": "2026-12-10",
  "anomalies": [
    {
      "type": "AMOUNT_MISMATCH",
      "payment_reference": "PAY-2026-000004",
      "override_amount": "120.00"
    },
    {
      "type": "FAILED_BUT_IN_FILE",
      "payment_reference": "PAY-2026-000005",
      "amount": "200.00"
    }
  ]
}
```

* **Supported Anomaly Injection Modes:**
  1. `AMOUNT_MISMATCH`: Writes `override_amount` (e.g., `"120.00"` instead of PayLink's `"125.50"`) into the `amount` column for `payment_reference`.
  2. `FAILED_BUT_IN_FILE` (**Hard Case 7**): Includes a `payment_reference` in the settlement CSV whose status in PayLink is `Failed`, causing reconciliation to flag a `FAILED_BUT_IN_FILE` difference for support review.
  3. `COMPLETED_BUT_MISSING`: Omits a `Completed` payment from the generated CSV.
  4. `NOT_FOUND_IN_PAYLINK`: Appends a synthetic row (e.g., `PAY-2026-999999,99.00,EC-UNKNOWN,2026-12-10T23:59:00Z`) that does not exist in PayLink's database.

---

## 9. ElectroCo V2 Compatibility

### 9.1 Architectural Isolation Guarantee `[Official]`

In Phase 2 (Task C10), ElectroCo upgrades to API v2. By design, **100% of the change is absorbed inside the ElectroCo V2 adapter and configuration**:

* **Unchanged Modules:** `PaymentService`, `WalletService`, `FeeService`, `FraudService`, `Notifications`, `Reconciliation`, and the database schema remain completely unmodified.
* **Modified or Added Files:**
  * Added: `app/modules/billers/adapters/electroco_v2.py` (`ElectroCoV2Adapter` implementing `BillerAdapter`).
  * Updated: `app/modules/billers/factory.py` (selects `ElectroCoV2Adapter` when `ELECTROCO_API_VERSION=v2`) and `.env.example` / config (`ELECTROCO_API_VERSION`, `ELECTROCO_V2_SECRET`).
  * Updated: `mock_billers/` (adds `/electroco/v2/*` routes alongside `/electroco/v1/*`).

### 9.2 V1 vs. V2 Wire Contract Differences `[Official + Proposed]`

| Aspect | ElectroCo V1 (`ELECTROCO_API_VERSION=v1`) | ElectroCo V2 (`ELECTROCO_API_VERSION=v2`) | Adapter Conversion Responsibility |
| :--- | :--- | :--- | :--- |
| **Inquiry Endpoint** | `POST /electroco/v1/inquiries` | `POST /electroco/v2/bills/lookup` `[Proposed]` | Configured in `ElectroCoV2Adapter`. |
| **Payment Endpoint** | `POST /electroco/v1/payments` | `POST /electroco/v2/transactions` `[Proposed]` | Configured in `ElectroCoV2Adapter`. |
| **Re-query Endpoint** | `GET /electroco/v1/payments/{payment_reference}` | `GET /electroco/v2/transactions/{payment_reference}` `[Proposed]` | Configured in `ElectroCoV2Adapter`. |
| **Field Names** `[Official]` | `meter_number`, `amount_egp`, `payment_reference`, `biller_txn_id` | `meter_id`, `amount_piasters`, `external_ref`, `provider_receipt_id` `[Proposed]` | Maps `BillInquiry` and `BillerRequest` fields to V2 schema. |
| **Monetary Unit** `[Official]` | EGP string (`"350.00"`) | Integer piasters (`35000`) | Outbound: `int((amount_egp * Decimal("100")).quantize(Decimal("1")))`. Inbound: `(Decimal(amount_piasters) / Decimal("100")).quantize(Decimal("0.01"))`. |
| **Request Signing** `[Official]` | None | `X-Signature` and `X-Timestamp` headers `[Proposed]` | Computes `HMAC-SHA256` hex digest over `"{timestamp}.{raw_body}"` using `ELECTROCO_V2_SECRET`. |

### 9.3 Piaster Conversion and HMAC-SHA256 Signing Specification `[Proposed]`

1. **Exact Piaster Conversion (No Floating Point):**
   * Outbound (`EGP -> Piasters`): `amount_piasters = int((amount_egp * Decimal("100")).to_integral_value())` (e.g., `Decimal("350.00") -> 35000`).
   * Inbound (`Piasters -> EGP`): `amount_egp = (Decimal(amount_piasters) / Decimal("100")).quantize(Decimal("0.01"))` (e.g., `35000 -> Decimal("350.00")`).

2. **Request Signing (`X-Timestamp` and `X-Signature`):**
   * Every V2 HTTP request (`POST` and `GET`) includes:
     * `X-Timestamp`: Current UTC ISO-8601 timestamp (e.g., `2026-12-10T10:15:30Z`).
     * `X-Signature`: Lowercase hex `HMAC-SHA256` digest computed with key `ELECTROCO_V2_SECRET` over the UTF-8 string `f"{timestamp}.{raw_body}"` (where `raw_body` is the exact serialized JSON string for `POST`, or `""` for `GET`).
   * If `X-Signature` is missing or invalid, ElectroCo V2 returns `401 Unauthorized` (`INVALID_SIGNATURE`), which the adapter maps to `BillerResult.REFUSED` (`error_code="INVALID_SIGNATURE"`).

### 9.4 ElectroCo V2 Sample Payloads `[Proposed]`

* **ElectroCo V2 – Bill Inquiry (`POST /electroco/v2/bills/lookup`):**
  * **Headers:**

```http
Content-Type: application/json
X-Timestamp: 2026-12-10T10:15:25Z
X-Signature: 4b227777d4dd1fc61c6f884f48641d02b4d121d3fd328cb08b5531fcacdabf8a
```

  * **Request:**

```json
{
  "meter_id": "123456789"
}
```

  * **Response (`200 OK` -> adapter returns `Decimal("350.00")`):**

```json
{
  "outcome": "OK",
  "meter_id": "123456789",
  "amount_piasters": 35000
}
```

* **ElectroCo V2 – Bill Payment (`POST /electroco/v2/transactions`):**
  * **Headers:**

```http
Content-Type: application/json
X-Timestamp: 2026-12-10T10:15:30Z
X-Signature: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
```

  * **Request:**

```json
{
  "external_ref": "PAY-2026-000001",
  "meter_id": "123456789",
  "amount_piasters": 35000
}
```

  * **Response (`200 OK` -> `BillerResult.CONFIRMED`):**

```json
{
  "outcome": "SETTLED",
  "external_ref": "PAY-2026-000001",
  "provider_receipt_id": "ECV2-900142",
  "amount_piasters": 35000,
  "settled_at": "2026-12-10T10:15:30Z"
}
```

* **ElectroCo V2 – Payment Status Re-query (`GET /electroco/v2/transactions/{payment_reference}`):**
  * **Headers:**

```http
X-Timestamp: 2026-12-10T10:16:30Z
X-Signature: e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

  * **Response (`200 OK` -> `BillerResult.CONFIRMED`):**

```json
{
  "outcome": "SETTLED",
  "external_ref": "PAY-2026-000001",
  "provider_receipt_id": "ECV2-900142",
  "amount_piasters": 35000,
  "settled_at": "2026-12-10T10:15:42Z"
}
```