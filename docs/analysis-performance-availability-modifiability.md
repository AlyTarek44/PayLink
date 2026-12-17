# Performance, availability and modifiability of the chosen architecture

Choice: modular monolith (ADR-1) with Notifications and Reconciliation moved behind a Redis
Streams broker (ADR-4), PostgreSQL 16, Docker Compose on one machine.

## Performance (target: 100 payments per second for 1 minute)

- Money movement is in-process and in one database transaction, so there is no network hop
  between Payments, Wallet and Fees. The expensive call is the biller; mock billers answer
  in milliseconds, real billers are the limit.
- Measured with `scripts/load_test.py` (open-loop, fixed rate) against the money-core
  top-up endpoint, 2 uvicorn workers, local Postgres 16, 2 vCPU: **6000 requests in 60 s,
  100.0 per second, 0 errors, p50 11 ms, p95 16 ms, p99 20 ms.** This proves the tool and the
  database path; the full `pay` scenario (inquiry plus payment against mock billers) must be
  run once Payments is merged: `python scripts/load_test.py --scenario pay --rate 100 --seconds 60`.
- Slow work is off the request path: notifications and reconciliation run in workers.
- Expected bottleneck: row locks on a hot wallet (hard case 4 serialises payments of the same
  customer by design) and the connection pool. Scale by adding uvicorn workers first.

## Availability

- A biller outage affects only that biller: each adapter has its own timeout and failure
  becomes `NO_ANSWER`/Unknown for that payment; other billers keep working (brief NFR).
- SMS provider down: the payment still completes; SMS is retried 3 times and then marked
  UNDELIVERED (hard case 5, tested).
- Worker or Redis restart: unacknowledged events are redelivered, duplicates are ignored.
- Deployment: `scripts/deploy.sh` checks `/health` and rolls back to the previous image tag
  on failure (`scripts/rollback.sh`). Weak point: one machine and one database are a single
  point of failure (see `docs/deployment-comparison.md` for the cloud alternatives).
- Data safety: money is `DECIMAL(19,2)`, balances come from the ledger, migrations are
  versioned (Alembic) and tested against real Postgres in CI.

## Modifiability

- New biller: one adapter class, one configuration entry, one catalog row (`POST /api/v1/admin/billers`);
  Payments, Wallet, Fees and Notifications are not edited (hard case 8 test).
- New notification channel or template: a provider class and a `message_template` row.
- Swap the broker: implement the same `publish`/`consume` pair; Payments is untouched.
- Cost of the monolith: modules deploy together; the rule "talk only through ports" is
  enforced by review, not by tooling.
