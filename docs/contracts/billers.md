# PayLink Biller Integration Contract (`docs/contracts/billers.md`)

> **Document Owner:** Abdelrahman (Biller Integration)  
> **Consumers:** Aly (Payment Engine & Fraud), Mohamed (Catalog, Notifications, Reconciliation & DevOps), Person A (Money Core & Hard Case 8)  
> **Status:** Phase 2 Contract Freeze (v1.1)

---

## 1. Purpose and Scope

This document defines the integration contracts between PayLink's Biller Integration module (`app/modules/billers/`), the external utility billers, and PayLink's internal `mock-billers` service (`mock_billers/`). Its purpose is to establish stable wire formats, normalized domain outcomes, timeout and re-query safety rules, callback validation rules, mock failure switches, and settlement file schemas so Persons A, B, C, and D can implement and test their modules independently.

### Official Requirements vs. Proposed Conventions

Every requirement in this specification is tagged to distinguish fixed course rules from team-defined API details:

* **`[Official]`**: Mandated directly by the *PayLink Year Work Project Brief* or Phase 1 design artifacts (`docs/design/er-diagram.puml`, `docs/design/class-diagram.puml`, `docs/design/state-diagram.puml`). Cannot be altered without team and TA alignment.
* **`[Proposed]`**: Team-defined HTTP paths, JSON/XML field names, status/error codes, mock control headers, and CSV columns invented to satisfy the official behaviors.

### Supported Billers Overview

| Biller Code (`biller.code`) | Biller Name | Category (`service_category`) | Protocol & Format `[Official]` | Interaction Mode `[Official]` | Target Latency `[Official]` | Live Inquiry `[Official]` | Live Status Re-query `[Proposed]` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `ELECTROCO` | ElectroCo | `ELECTRICITY` | REST / JSON over HTTP | Synchronous | `< 1s` | Yes (`meter_number`) | Yes (`GET`) |
| `AQUACO` | AquaCo | `WATER` | SOAP-style XML over HTTP | Synchronous | `2s - 4s` | Yes (`customer_number`) | Yes (`SOAP`) |
| `TOPUPNET` | TopUpNet | `MOBILE_TOP_UP` | REST / JSON over HTTP | Asynchronous (`202` + Callback) | Immediate ACK + delayed webhook | Optional subscriber check (`phone_number`) | Yes (`GET`) |
| `NETCO` | NetCo | `INTERNET` | CSV Batch Files | Offline Daily Batch | Next-morning result file | **No** (Unsupported) | **No** (Batch result CSV only) |

---

## 2. Common Integration Conventions and Payment Reference

### 2.1 Architecture and `BillerAdapter` Interface `[Official + Proposed]`

All biller-specific protocols, field mappings, unit conversions, and signing logic are encapsulated behind the `BillerAdapter` interface and instantiated via `BillerFactory` (`app/modules/billers/factory.py`). Shared payment orchestration (`PaymentService`) never branches on biller codes or protocol types.

* **`BillerAdapter` Interface Methods:**
  * `inquire(inquiry: BillInquiry) -> Decimal`: Queries the biller for the amount due in EGP. Raises `InquiryNotSupportedError` for batch-only billers (`NETCO`) or `BillerInquiryError` if the account or meter is invalid.
  * `pay(request: BillerRequest) -> BillerResult`: Submits a payment request to the biller (or queues it for daily batch export in `NETCO`) and returns a normalized `BillerResult`.
  * `query_status(reference: str) -> BillerResult`: Re-queries a live or asynchronous biller for the current outcome of an `Unknown` payment. For `NETCO`, calling `query_status()` raises `StatusQueryNotSupportedError` because NetCo resolves statuses exclusively via its next-morning batch result file (see Section 6.4).
* **`BillerFactory` Configuration:**
  * Maps `biller.code` (and version flags such as `ELECTROCO_API_VERSION`) from environment/application configuration to a concrete adapter class, injecting `BILLER_TIMEOUT_SECONDS` and service base URLs.
  * Adding a new biller (Hard Case 8) requires only adding a new adapter class, registering it in configuration, and inserting catalog rows—zero changes to `PaymentService`, `WalletService`, `Fees`, or `Notifications`.

### 2.2 Normalized `BillerResult` Mapping `[Official]`

Every adapter translates protocol-specific responses into the Phase 1 `BillerResult` enum (`docs/design/class-diagram.puml`), which Person B's `apply_biller_result()` maps to `PaymentState` transitions:

| `BillerResult` | Meaning | Resulting `PaymentState` Transition | Wallet and System Action |
| :--- | :--- | :--- | :--- |
| `CONFIRMED` | Biller accepted and settled the payment. | `SentToBiller` or `Unknown` -> `Completed` | Capture hold (`CHARGE`), credit `FEE_INCOME` (and agent `COMMISSION`), send receipt. |
| `REFUSED` | Biller authoritatively rejected the payment, or non-receipt is confirmed after the full retry window / reconciliation. | `SentToBiller` or `Unknown` -> `Failed` (-> `Refunded`) | Release hold (`RELEASE`) back to customer available balance, send failure SMS/push. |
| `ACCEPTED` | Asynchronous or batch biller accepted the request for deferred processing (`TOPUPNET` HTTP `202` or `NETCO` batch queued). | Stays in `SentToBiller` | Funds remain held; awaits callback (`TOPUPNET`) or next-morning batch result CSV (`NETCO`). |
| `NO_ANSWER` | HTTP timeout (`> 10s`), connection error, HTTP `5xx`, in-progress status, or an inconclusive early `NOT_FOUND` during active retries. | `SentToBiller` -> `Unknown` (or remains `Unknown`) | **Never auto-refunded.** Funds stay held; scheduled for status re-query retries (live/async billers only). |

### 2.3 Timeout and Re-query Schedule `[Official + Proposed]`

* **Live Biller Timeout:** `BILLER_TIMEOUT_SECONDS = 10` (configurable). Applies to all synchronous and initial asynchronous HTTP calls (`ELECTROCO`, `AQUACO`, `TOPUPNET`). Does **not** apply to `NETCO` batch queuing.
* **Unknown Handling:** If a live biller does not respond within `10` seconds, the adapter catches the timeout and returns `BillerResult.NO_ANSWER`. The payment transitions to `Unknown` and funds remain in `HELD` balance.
* **Re-query Retries:** Payments in `Unknown` for live/asynchronous billers (`ELECTROCO`, `AQUACO`, `TOPUPNET`) are re-queried via `adapter.query_status(payment_reference)` up to **3 times** at configurable intervals defaulting to **1 minute**, **5 minutes**, and **15 minutes** (`RETRY_DELAYS_SECONDS = [60, 300, 900]`), recorded in `retry_attempt`. If still `NO_ANSWER` after 3 attempts, the payment waits in `Unknown` for nightly reconciliation.

### 2.4 Re-query Safety Rules: Authoritative `REFUSED` vs. Transient `NOT_FOUND` `[Official + Proposed]`

Because a payment in `Unknown` may still be queued, in transit, or subject to read-replica lag at the biller after a network timeout, releasing a hold prematurely risks paying the biller while refunding the customer. Adapters and the retry worker must follow these strict rules during `query_status()`:

1. **Authoritative Business Refusal (`REFUSED` at any attempt):** A biller may return an immediate terminal refusal (`BillerResult.REFUSED`) on any re-query attempt **only** when it has a persisted, finalized rejection record for `payment_reference` (for example, `BILL_ALREADY_PAID`, `AQ_ERR_OVERPAY`, or `SUBSCRIBER_BARRED`) and guarantees it will never settle that transaction.
2. **In-Progress State (`NO_ANSWER` at any attempt):** If the biller reports the payment is still queued or processing (`status = "pending"` or `"processing"`), the adapter returns `BillerResult.NO_ANSWER`. The payment stays in `Unknown` with funds held.
3. **Missing Record (`NOT_FOUND` / HTTP `404` / `AQ_ERR_NOT_FOUND`):**
   * **During Retry Attempts 1 and 2 (`1m` and `5m`):** A missing record is treated as **inconclusive** because the initial request may still be traversing a slow upstream queue or experiencing eventual consistency delay. The adapter maps `NOT_FOUND` to `BillerResult.NO_ANSWER` so the payment remains safely in `Unknown` and the hold is preserved.
   * **At Final Retry Attempt 3 (`15m`, i.e., `attempt_number = 3`, `>= 21` minutes after `sent_at`) or Nightly Reconciliation:** Once the biller's maximum ingestion and processing window has elapsed (`attempt_number = 3`) and the biller still confirms `NOT_FOUND`, the missing record is treated as authoritative non-receipt (`BillerResult.REFUSED`), transitioning `Unknown` -> `Failed` -> `Refunded` and releasing the hold.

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

* **Explicitly Refused Response (`200 OK` or `422 Unprocessable Entity` -> `BillerResult.REFUSED`):**

```json
{
  "status": "refused",
  "payment_reference": "PAY-2026-000001",
  "error_code": "BILL_ALREADY_PAID",
  "message": "Payment was rejected by ElectroCo billing engine"
}
```

* **Not Found Response (`404 Not Found` -> `NO_ANSWER` on attempts 1–2; `REFUSED` on attempt 3):**

```json
{
  "status": "not_found",
  "payment_reference": "PAY-2026-000001",
  "error_code": "PAYMENT_NOT_RECORDED",
  "message": "No payment recorded for reference PAY-2026-000001"
}
```

### 3.4 ElectroCo V1 Error and Status Mapping `[Proposed]`

| HTTP Status | `status` / `error_code` | `BillerResult` | Notes |
| :--- | :--- | :--- | :--- |
| `200` | `status = "confirmed"` | `CONFIRMED` | Payment settled. |
| `200` / `400` / `422` | `status = "refused"` (`METER_NOT_FOUND`, `BILL_ALREADY_PAID`, `INVALID_AMOUNT`) | `REFUSED` | Authoritative business refusal; safe to release hold immediately. |
| `200` (on `GET` re-query) | `status = "processing"` | `NO_ANSWER` | Still in progress; keeps payment in `Unknown`. |
| `404` (on `GET` re-query) | `status = "not_found"` (`PAYMENT_NOT_RECORDED`) | `NO_ANSWER` (attempts 1–2) / `REFUSED` (attempt 3) | Treated as transient on attempts 1–2 (`1m`, `5m`); only releases hold at attempt 3 (`15m`) or nightly reconciliation (see Section 2.4). |
| `500` / `502` / `503` / Timeout (`> 10s`) | `INTERNAL_ERROR` or socket timeout | `NO_ANSWER` | Transitions to `Unknown`; retry at `1m`, `5m`, `15m`. |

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

* **Response XML (`200 OK`):** Returns `<aq:PayWaterBillResponse>` with `<aq:ResultCode>00</aq:ResultCode>` (`CONFIRMED`), an authoritative rejection code such as `<aq:ResultCode>AQ_ERR_OVERPAY</aq:ResultCode>` (`REFUSED`), `<aq:ResultCode>AQ_ERR_PENDING</aq:ResultCode>` (`NO_ANSWER`), or `<aq:ResultCode>AQ_ERR_NOT_FOUND</aq:ResultCode>` (governed by the Section 2.4 retry-attempt rule).

### 4.4 AquaCo Error Code Mapping `[Proposed]`

| `<aq:ResultCode>` | Meaning | `BillerResult` | Failure Reason Propagated to `Payment` / SMS |
| :--- | :--- | :--- | :--- |
| `00` | Payment settled | `CONFIRMED` | None |
| `AQ_ERR_OVERPAY` | Paid amount exceeds bill due `[Official]` | `REFUSED` | `"AquaCo refused payment: amount exceeds bill balance"` |
| `AQ_ERR_ACCOUNT_NOT_FOUND` | Unknown `<aq:AccountRef>` | `REFUSED` | `"AquaCo refused payment: invalid customer account number"` |
| `AQ_ERR_ACCOUNT_SUSPENDED` | Water meter/account disconnected | `REFUSED` | `"AquaCo refused payment: customer account is suspended"` |
| `AQ_ERR_PENDING` | Transaction still queued in AquaCo billing core | `NO_ANSWER` | Remains in `Unknown` for next re-query attempt. |
| `AQ_ERR_NOT_FOUND` | Payment reference not found during re-query | `NO_ANSWER` (attempts 1–2) / `REFUSED` (attempt 3) | `"AquaCo confirmed payment was not received"` (only at attempt 3 or reconciliation; see Section 2.4). |
| `AQ_ERR_SYS_BUSY` / HTTP `5xx` / Timeout | Transient SOAP server failure or `> 10s` timeout | `NO_ANSWER` | Transitions to `Unknown`. |

---

## 5. TopUpNet Contract and Callbacks

* **Biller Code:** `TOPUPNET` (`ServiceCategory.MOBILE_TOP_UP`) `[Official]`
* **Base URL (`mock-billers`):** `http://mock-billers:8001/topupnet/v1` `[Proposed]`
* **Protocol and Behavior:** REST over HTTP, `Content-Type: application/json`, **asynchronous**. Initially responds `"accepted"`, then sends an HTTP `POST` callback to PayLink's callback URL seconds or minutes later with `"success"` or `"failed"` `[Official]`.
* **Catalog Input Field:** `phone_number` (`FieldType.PHONE_NUMBER`, required) `[Official]`.

### 5.1 TopUpNet – Subscriber Check / Inquiry `[Proposed]`

Mobile top-ups allow customer-chosen amounts (validated against `biller_service.min_amount` and `biller_service.max_amount`). `inquire()` verifies the mobile number is active and returns `Decimal("0.00")` (or the requested top-up amount if supplied in `BillInquiry.input_values`).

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
| **7. Valid First Callback** | All checks pass and no prior non-duplicate callback exists | `200 OK` (`acknowledged`) | Persisted with `is_duplicate = false` | Calls `apply_biller_result()` (`"success"` -> `CONFIRMED` -> `Completed`; `"failed"` -> `REFUSED` -> `Failed` -> `Refunded`). |

### 5.5 TopUpNet – Payment Status Re-query `[Proposed]`

Used if a `TOPUPNET` payment transitions to `Unknown` because the callback did not arrive within the expected callback-wait window.

* **Endpoint:** `GET /topupnet/v1/topups/{payment_reference}`
* **Response (`200 OK`):**
  * `"status": "pending"` -> maps to `BillerResult.NO_ANSWER` (remains `Unknown`).
  * `"status": "success"` -> maps to `BillerResult.CONFIRMED`.
  * `"status": "failed"` -> maps to `BillerResult.REFUSED` (only when TopUpNet has a finalized failure record).
* **Response (`404 Not Found`):** Governed by the Section 2.4 retry-attempt rule (`NO_ANSWER` on attempts 1–2; `REFUSED` only on attempt 3 or nightly reconciliation).

---

## 6. NetCo Batch CSV Contract

* **Biller Code:** `NETCO` (`ServiceCategory.INTERNET`) `[Official]`
* **Catalog Input Field:** `customer_number` (`FieldType.CUSTOMER_NUMBER`, required; exported as `account_number` in CSV) `[Official + Proposed]`.

### 6.1 Architectural Distinction: Batch vs. Real-Time/Async Billers `[Official]`

Unlike `ELECTROCO`, `AQUACO`, and `TOPUPNET`, NetCo operates exclusively via **offline daily CSV file exchange**:

| Dimension | Live / Async HTTP Billers (`ELECTROCO`, `AQUACO`, `TOPUPNET`) | Batch CSV Biller (`NETCO`) |
| :--- | :--- | :--- |
| **Bill Inquiry (`inquire()`)** | Supported over HTTP before payment. | **Not supported.** `NetCoAdapter.inquire()` raises `InquiryNotSupportedError`; customer enters the payment amount directly. |
| **Payment Execution (`pay()`)** | Real-time HTTP `POST` with `10s` socket timeout. | Appends/writes payment record to the daily outgoing batch CSV (`netco_outgoing_YYYY-MM-DD.csv`) and returns `BillerResult.ACCEPTED`. |
| **`10s` Timeout & Re-query Loop** | Applies to every HTTP call; timeout -> `Unknown` -> `1m`/`5m`/`15m` `query_status()` retries. | **Does not apply.** Payment remains in `SentToBiller` with funds held until next morning's batch result file is ingested. |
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
* **Batch File Resolution:** Every `NETCO` payment transitions from `FundsHeld` -> `SentToBiller` when written to the outgoing batch file and stays in `SentToBiller` (with funds held) until PayLink's batch ingestion job processes `netco_results_YYYY-MM-DD.csv` the next morning:
  * Rows with `status = SUCCESS` (and matching `amount`) invoke `apply_biller_result(reference, BillerResult.CONFIRMED)` -> `Completed`.
  * Rows with `status = FAILED` invoke `apply_biller_result(reference, BillerResult.REFUSED, reason=failure_reason)` -> `Failed` -> `Refunded`.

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
| **Re-query Endpoint** | `GET /electroco/v1/payments/{payment_reference}` | `GET /electroco/v2/transactions/{payment_reference}` `[Proposed]` | Configured in `ElectroCoV2Adapter`.