# Person D cheat sheet: Catalog, Notifications, Reconciliation, DevOps, Broker

**One sentence each**
- Catalog: admin manages billers/services/input fields; customers browse; Payments calls `get_service(code)`.
- Notifications: Observer. `NotificationPublisher.publish` -> `NotificationService.on_event` -> SMS/push; retries 3 times then `UNDELIVERED`.
- Reconciliation: parse biller CSV, compare with PayLink payments, store a report with differences.
- DevOps: Alembic (31 tables), CI with Postgres and 70% coverage gate, deploy with health check and rollback.
- Broker: Redis Streams; workers consume `paylink.events`.

**Where**
| What | Path |
|---|---|
| Catalog | `app/modules/catalog/` (`service.py`, `api.py`, `models.py`) |
| Observer subject | `app/modules/notifications/publisher.py` |
| Observer + retries | `app/modules/notifications/service.py` (`on_event`, `process_retries`, `MAX_RETRIES = 3`) |
| Providers | `app/modules/notifications/providers.py` |
| Reconciliation rules | `app/modules/reconciliation/service.py` (`_compare_listed`, `_compare_missing`) |
| CSV parser | `app/modules/reconciliation/parser.py` |
| Payment table adapter | `app/modules/reconciliation/sql_gateway.py` |
| Broker | `app/broker/bus.py`, `workers.py`, `factory.py`, `run.py` |
| Migrations | `migrations/versions/0001_*.py`, `0002_*.py`; run by `scripts/bootstrap.py` |
| Pipeline | `.github/workflows/ci.yml`, `scripts/deploy.sh`, `scripts/rollback.sh` |

**Hard cases**
- 5 (SMS provider down): `tests/notifications/test_notifications.py::test_hard_case_5_*`. Payment is already committed; observer errors are swallowed; SMS row stays PENDING, `process_retries` x3 -> UNDELIVERED; push is unaffected.
- 7 (Failed but in settlement file): `tests/reconciliation/test_reconciliation.py::test_hard_case_7_*`. Flagged `FAILED_BUT_IN_FILE`, `reviewed = false`; the payment is not changed.

**Numbers to remember**
- Retries: 3 (so 4 attempts in total). Coverage gate: 70%. Tables: 31 (14 + 17). Load target: 100/s for 60 s.
- Difference types: `FAILED_BUT_IN_FILE`, `COMPLETED_BUT_MISSING`, `NOT_FOUND_IN_PAYLINK`, `AMOUNT_MISMATCH`.
- Unknown payment: file lists it -> Completed; file does not -> Failed.

**Likely live changes and where to make them**
- "Retry 5 times": change `MAX_RETRIES` in `notifications/service.py` and the test.
- "Add an EMAIL channel": add a provider, add `EMAIL` to `CHANNELS_BY_EVENT`, set `providers["EMAIL"]`.
- "Flag amounts that differ by less than 1 EGP as OK": `_compare_listed` in `reconciliation/service.py`.
- "Add a new difference type": enum in `reconciliation/models.py` plus one branch in the service.
- "Different broker": new class with `publish`/`consume`; change `app/broker/factory.py`.
- "Rollback by hand": `scripts/rollback.sh`.

**Why these choices** (ADR-1, ADR-4): modular monolith keeps money in one transaction; Redis Streams is the lightest broker that gives consumer groups, ack and redelivery.
