# PayLink Deployment Comparison

This one-page comparison evaluates PayLink's current **local Docker Compose deployment** against two cloud alternatives—a **Cloud Virtual Machine** (e.g., AWS EC2 / GCP Compute Engine) and a **Managed Container Service** (e.g., Google Cloud Run / AWS ECS Fargate + Cloud SQL / RDS)—across **cost**, **scaling**, and **operational risk**.

---

## Side-by-Side Comparison

| Dimension | Option 1: Local Docker Compose (Current) | Option 2: Single Cloud VM (e.g., `e2-medium` / `t3.medium` + Docker Compose) | Option 3: Managed Containers + Managed DB (e.g., Cloud Run / ECS Fargate + Cloud SQL / RDS) |
|---|---|---|---|
| **Architecture** | `api`, `db` (Postgres 16), `mock-billers`, and broker running on one team laptop via `docker compose`. | Same `docker-compose.yml` stack deployed over SSH/GitHub Actions onto one Linux VM with a reverse proxy (Caddy/Nginx) and TLS. | Stateless `api` and async workers (Notifications, Reconciliation) run as auto-scaled containers; PostgreSQL runs on a managed HA instance; managed queue/broker. |
| **Estimated Monthly Cost** | **\$0/month** (existing team hardware and power). Suitable for development, CI smoke tests, and course demos. | **~\$35–\$60/month** (2 vCPU / 4 GB RAM VM + 50 GB SSD + static IP + automated snapshots). Predictable flat cost. | **~\$120–\$250/month** at baseline (managed Postgres HA ~\$70–\$120, container compute ~\$30–\$80, managed broker/logging ~\$20–\$50); scales with traffic. |
| **Scaling & Performance** | **Vertical only (single machine).** Easily hits 100 req/s locally against mocks, but cannot scale horizontally or handle peak bill-day spikes (e.g., end-of-month utility rush). | **Vertical scaling with downtime** (resize VM and restart). Single Postgres instance and single API host become a bottleneck under high concurrency. | **Automatic horizontal scaling** of stateless API and worker containers (0 to N instances) plus read replicas and connection pooling for Postgres. |
| **Availability & Resilience** | **Low.** Laptop sleep, Wi-Fi drop, or hardware failure takes down the entire payment stack. No automated failover. | **Medium (~99.5%).** Always-on datacenter power/network, but the VM is still a single point of failure (SPoF) for both API and database. | **High (99.9%–99.95%).** Multi-zone managed Postgres failover, zero-downtime rolling container deploys, automatic health-check restarts. |
| **Security & Regulatory Risk** | **High for production.** No public TLS, physical laptop theft risk, manual secret management (`.env`), no off-host encrypted backups. | **Medium.** Requires manual OS patching, firewall hardening, TLS renewal, and custom backup scripts. Misconfiguration risks exposing DB ports. | **Low.** Managed IAM, Secret Manager, private VPC networking, automated encrypted backups with point-in-time recovery (critical for financial ledger/audit logs). |
| **Deployment & Rollback** | Fast (`docker compose up -d --build`), rollback by re-tagging previous image locally. Zero cloud vendor lock-in. | Simple CI/CD via SSH + `docker compose pull && up -d`; rollback by reverting image tag. Low vendor lock-in. | Built-in revision traffic splitting and instant one-click rollback on failed health checks. Moderate vendor lock-in (managed IAM/DB/queue APIs). |

---

## Recommendation for PayLink

1. **Today (Phase 2 / Course Demo):** **Local Docker Compose** is the right choice—\$0 cost, reproducible two-command startup (`cp .env.example .env && docker compose up -d --build`), and direct GitHub Actions local deployment with health-check and rollback verification.
2. **Early Pilot (First 1,000–10,000 Users):** **Cloud VM** gives a low-cost (\$35–\$60/mo) public staging environment with minimal changes to the existing Compose setup, provided automated off-host PostgreSQL backups are enabled.
3. **Production Financial Launch (Egyptian Regulators & Peak Bill Days):** **Managed Containers + Managed PostgreSQL** is mandatory. Because PayLink holds customer wallet funds and must maintain an immutable audit trail (FR-5, FR-25, NFR-5), automated point-in-time DB recovery, multi-zone failover, private networking, and zero-downtime rollbacks outweigh the higher monthly infrastructure cost.
