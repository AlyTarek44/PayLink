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
| **Mock Billers** | `mock_billers/` | Standalone FastAPI mock service with configurable failure/delay switches |

## Key Contracts & Documentation

- [docs/requirements.md](docs/requirements.md) — 27 user stories, 6 NFRs, and resolved ambiguities
- [docs/contracts/money-core.md](docs/contracts/money-core.md) — Wallet, Fees, Audit contracts & worked double-entry ledger
- [docs/contracts/payments.md](docs/contracts/payments.md) — Payment Engine & Fraud contract
- [docs/contracts/billers.md](docs/contracts/billers.md) — Biller wire formats, callbacks, retries & settlement CSV
- [docs/deployment-comparison.md](docs/deployment-comparison.md) — Local Compose vs. Cloud VM vs. Managed Containers
- [docs/prompt-log.md](docs/prompt-log.md) — AI prompt engineering log

## Running Tests & Linting Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest --cov=app --cov-report=term-missing
```
