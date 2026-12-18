# ADR-2: How Modules Communicate (in-process ports and events now, broker later)

- **Status:** Accepted
- **Date:** 2026-12-17
- **Owner:** Person B (Ali)

## Context

PayLink is a modular monolith (ADR-1): accounts, fees, catalog, billers, payments, fraud,
notifications and reconciliation live in one codebase and one database. Payments is the module
that talks to all the others during one payment: it asks the catalog for the service, the fees
module for the fee, the wallet to hold money, the biller to confirm, and notifications to tell
the customer. We need a rule for how modules talk, so that they can be tested alone and one day
split into services without rewriting Payments.

## Options

| | A. Direct imports of the other module's classes | B. Ports (interfaces) + in-process calls, events for side effects | C. HTTP calls between modules | D. Message broker for everything |
|---|---|---|---|---|
| Test a module alone with fakes | Hard: real classes are imported | Easy: a fake implements the port | Needs a running server or mocks | Needs a broker |
| Coupling between teams | High: a change in a class breaks others | Low: only the port and the contract are shared | Low | Low |
| Speed and simplicity on a laptop | Best | Best | Slower, more containers | Heavy |
| Money consistency (hold, capture, release in one transaction) | Yes | Yes: one shared session, Payments commits | Hard: no shared transaction | Hard: eventual only |
| Can be split into services later | No | Yes: replace the adapter behind the port | Already split | Already split |

## Decision

**Option B: synchronous in-process calls through ports, plus events for side effects.**

- **Ports.** Payments depends on small interfaces in `app/modules/payments/ports.py` (wallet,
  biller gateway, catalog, fees, notifications, account block). The real services (for example
  `WalletService`, `FeeService`, `AccountsService`, `CatalogService`) fit these ports, and the
  tests use fakes from `tests/fakes/`.
- **Contract first.** The ports and the data they exchange are written in
  `docs/contracts/payments.md` (v1.0) and `docs/contracts/money-core.md`.
- **Money stays in one transaction.** Modules share one database session. Services only
  `flush()`; `PaymentService` owns `commit()` and `rollback()`, and the request commits once at
  the end, so the hold, the biller result, the capture or release, the fee, the commission and
  the audit rows are saved together or not at all (see `docs/contracts/payments.md`, section 0).
- **Events for side effects.** After a state change commits, Payments calls
  `NotificationPort.publish(event_name, payload)`. The payload always has `event_id`,
  `customer_id` and `payment_reference`; consumers deduplicate on `event_id`. A failing
  subscriber never breaks the payment (hard case 5).
- **Broker later.** ADR-4 puts Redis Streams behind the same `publish` signature, so Payments
  does not change when events go through a broker.
- **Late biller results.** The billers module calls back into
  `PaymentService.apply_biller_result(payment_reference, response)` with the billers module's
  `BillerResponse`; reconciliation should use the same entry point.

## Consequences

- Good: fast unit tests with fakes, clear ownership, no network between modules, easy to
  explain and to demo.
- Good: moving one module out later means writing a new adapter for its port.
- Cost: modules share one database, so the rule "each module writes only its own tables" is a
  team convention, not enforced by the database.
- Cost: the fraud rules need account facts, so `FraudRule.check` takes a `FraudContext` that
  the orchestrator builds, not a `Payment`.
- Cost: the biller factory method is `BillerFactory.for_biller_code(biller_code)`, which
  differs from the first proposal in the contract; the code is the source of truth.
