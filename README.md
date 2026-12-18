# PayLink — Bill-Payment & Digital Wallet Backend

PayLink is an Egyptian utility bill-payment and digital wallet backend built with **FastAPI**, **SQLAlchemy 2.0**, **PostgreSQL**, and **Docker Compose**.

## Quick Start (2 Commands)

```bash
cp .env.example .env
docker compose up -d --build
```

Once running:
- **PayLink API & OpenAPI docs:** http://localhost:8000/docs (health: http://localhost:8000/health)
- **Mock Billers (ElectroCo, AquaCo, TopUpNet):** http://localhost:8001/docs (health: http://localhost:8001/health)

To stop and clean up:

```bash
docker compose down -v
```

## Deploy, Rollback and Broker

The database is created and seeded automatically when the `api` container starts (Alembic, then `python -m scripts.bootstrap`).

```bash
scripts/deploy.sh            # build tag = git SHA, start the stack, check /health, roll back on failure
scripts/rollback.sh          # return to the previous deployed tag (.deploy/previous_tag)
EVENT_BUS=redis docker compose --profile broker up -d --build   # Notifications + Reconciliation through Redis Streams
python scripts/load_test.py --scenario pay --rate 100 --seconds 60
```

On every push to `main` the CI `deploy` job runs `scripts/deploy.sh` on a self-hosted runner (the team laptop).

## Architecture & Modules

PayLink is structured as a modular monolith with explicit port/adapter boundaries:

| Module | Path | Responsibility |
|---|---|---|
| **Core** | `app/core/` | Settings, exact `Decimal` money helpers, SQLAlchemy session/unit-of-work, shared errors, money config seeder |
| **Accounts & Wallet** | `app/modules/accounts/` | Customers, agents, verification levels, ledger-derived balances, concurrency-safe holds, top-ups, blocking, limit policies |
| **Fees & Commissions** | `app/modules/fees/` | Strategy pattern (`FixedFeeStrategy`, `PercentageFeeStrategy`, `TieredFeeStrategy`), promotions, 40% agent commission |
| **Audit** | `app/modules/audit/` | Immutable `audit_record` on every money movement and admin action + NFR-5 compliance check |
| **Payment Processing** | `app/modules/payments/` | Payment ports, DTOs, state machine, fraud chain, idempotency, orchestration |
| **Biller Integration** | `app/modules/billers/` | Adapter + Factory patterns for ElectroCo, AquaCo, TopUpNet (callbacks + retries) |
| **Catalog** | `app/modules/catalog/` | Billers, services and input fields; admin add/edit/disable; `get_service` for Payments |
| **Notifications** | `app/modules/notifications/` | Observer publisher, SMS/push delivery, 3 retries then `UNDELIVERED` |
| **Reconciliation** | `app/modules/reconciliation/` | Settlement CSV vs. PayLink payments; flags `FAILED_BUT_IN_FILE` and three other differences |
| **Broker** | `app/broker/` | Redis Streams bus and the Notifications / Reconciliation workers (compose profile `broker`) |
| **Mock Billers** | `mock_billers/` | Standalone FastAPI mock service with configurable failure/delay switches |

## Key Contracts & Documentation

- [docs/requirements.md](docs/requirements.md) — 27 user stories, 6 NFRs, and resolved ambiguities
- [docs/contracts/money-core.md](docs/contracts/money-core.md) — Wallet, Fees, Audit contracts & worked double-entry ledger
- [docs/contracts/payments.md](docs/contracts/payments.md) — Payment Engine & Fraud contract
- [docs/contracts/billers.md](docs/contracts/billers.md) — Biller wire formats, callbacks, retries & settlement CSV
- [docs/deployment-comparison.md](docs/deployment-comparison.md) — Local Compose vs. Cloud VM vs. Managed Containers
- [docs/adr/](docs/adr/) — architecture decision records; [analysis](docs/analysis-performance-availability-modifiability.md)
- [docs/prompt-log.md](docs/prompt-log.md) — AI prompt engineering log

## Running Tests & Linting Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest --cov=app --cov-report=term-missing
```

## Scope note: authentication

Authentication and authorisation are out of scope: the brief's functional and non-functional requirements do not ask for them, and marks are for the backend behaviour. Callers identify the customer or agent with `customer_id` / `agent_id` in the request, and the admin, support and reconciliation endpoints are open. In production, each router would get a FastAPI dependency that checks a token and its role (customer, agent, support, admin), and `agent_id` would come from the token instead of the request body; no module's business logic would change.
