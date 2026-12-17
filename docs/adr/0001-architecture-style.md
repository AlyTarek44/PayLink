# ADR-1: Architecture style - modular monolith

- **Status:** Accepted
- **Date:** 2026-12-16
- **Owner:** Person D

## Context

PayLink has eight modules (Accounts and Wallet, Fees, Audit, Payments, Fraud, Billers, Catalog,
Notifications, Reconciliation) built by four people in three weeks. Payments touches money in
several modules at once: reserve funds, call a biller, capture or release, record fee and
commission, write audit. Brief NFR: no double charge and no negative balance; 100 payments per
second for 1 minute; adding a biller must touch only Biller Integration and configuration.

## Options

| | A. Modular monolith (one deployable, modules behind Python interfaces) | B. Microservices (one service and one database per module) | C. Layered monolith (no module boundaries) |
|---|---|---|---|
| Consistency of money | One database transaction covers hold, capture and ledger. | A payment spans 4+ services: needs sagas or two-phase commit; a failure half-way can leave funds held. | One transaction. |
| Delivery effort for 4 students | One repository, one image, one CI run. | 8 images, service discovery, network failures to handle, 8 pipelines. | Lowest. |
| Parallel work and ownership | Each person owns folders; contracts are Python `Protocol`s (`payments/ports.py`). | Clear, enforced by the network. | Everyone edits everything: merge conflicts, no clear owner. |
| Modifiability (new biller) | New adapter plus configuration; nothing else changes (tested). | Same. | Edits spread through payment code. |
| Performance | In-process calls; 100/s is easy on one machine. | Network hop per call; more to tune. | Same as A. |
| Later split | A module with a port can move behind HTTP or a broker without changing callers. | Already split. | Hard. |

## Decision

**Option A.** One FastAPI application, one PostgreSQL database, strict module boundaries:
modules talk only through the ports in `app/modules/payments/ports.py` (and the small ports
Reconciliation and Fees define for what they need). No module imports another module's ORM
models, except for reading its own tables.

Notifications and Reconciliation are the two places where a process split pays off, so they
are evolved through a broker in Phase 2 (see ADR-4); the rest stays one process.

## Consequences

- Good: money movement stays in one transaction (hard case 4 is testable with real locks);
  one `docker compose up` runs everything; module ownership maps to CODEOWNERS.
- Bad: a bug in one module can crash the whole API; the modules scale together. We accept
  this: the load target is met by one instance (see the performance analysis).
- Rule that keeps the option open: no module imports another module's internals. The CI
  lint step does not enforce this yet; code review does.
