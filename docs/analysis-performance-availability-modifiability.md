# Performance, availability and modifiability of the chosen architecture

Status: the 100/s target is verified for the money core and not yet for the full payment path.

Choice: modular monolith (ADR-1) with Notifications and Reconciliation moved behind a Redis
Streams broker (ADR-4), PostgreSQL 16, Docker Compose on one machine.

## Performance (target: 100 payments per second for 1 minute)

- Money movement is in-process and in one database transaction, so there is no network hop
  between Payments, Wallet and Fees. The expensive call is the biller; mock billers answer
  in milliseconds, real billers are the limit.
- Measured with `scripts/load_test.py` (open-loop, fixed rate), 2 uvicorn workers, local
  Postgres 16, on a shared 2 vCPU machine that also ran the mock billers and the load generator:
  - Money-core top-up endpoint: **6000 requests in 60 s, 100.0 per second, 0 errors, p95 16 ms.**
  - **Real payments** (`--scenario pay`, ElectroCo mock, catalog, fees, hold, capture, audit,
    SMS and push): 6000 sent, 5996 Completed, 4 errors, but only **26.5 per second** was
    sustained, so **the 100/s target was NOT met on this machine** (queueing: p50 83 s).
  - Profile of one payment: about 260 ms in total, of which 205 ms is the mock biller's
    simulated latency and about 55 ms is PayLink's own work (SQL and Python). At about 55 ms of
    CPU per payment, one core serves roughly 18 payments/s, so 100/s needs about 6 cores for
    the API alone. On 2 shared cores 26/s is what we should expect: it looks CPU-bound, not
    lock-bound (the biller wait does not hold a shared row lock), but this is not proven.
  - Next step: run `scripts/load_test.py --scenario pay --rate 100 --seconds 60` on the team
    laptop with `UVICORN_WORKERS` set to its core count (the Dockerfile default is 4) and record
    the result here. Cheap optimisations if it still falls short: fewer audit/state-history
    flushes per payment, one commit instead of several, and a connection pool sized for the workers.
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
