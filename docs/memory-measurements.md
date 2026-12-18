# Memory & Load Test Measurements

Environment: Local Docker Desktop on macOS (Intel), measured with `scripts/measure_memory.sh` and `scripts/load_test.py`.

## Memory Footprint Comparison

### `lean` — 2026-12-18T15:35Z

| Container | Memory used |
|---|---:|
| paylink-api-1 | 261.1 MiB |
| paylink-db-1 | 30.95 MiB |
| paylink-mock-billers-1 | 40.36 MiB |
| **Total** | **332.41 MiB** |

### `broker` — 2026-12-18T15:37Z

| Container | Memory used |
|---|---:|
| paylink-api-1 | 261.2 MiB |
| paylink-db-1 | 32.46 MiB |
| paylink-mock-billers-1 | 40.82 MiB |
| paylink-redis-1 | 12.68 MiB |
| paylink-notifications-worker-1 | 62.13 MiB |
| paylink-reconciliation-worker-1 | 62.50 MiB |
| **Total** | **471.79 MiB** |

### Overhead Summary

- **Added memory (`broker` vs `lean`):** `+139.38 MiB` (`+41.9%`)
- **Primary contributors:** the two background workers (`notifications-worker` at 62.13 MiB and `reconciliation-worker` at 62.50 MiB), while Redis itself only uses 12.68 MiB.

## Load Test Results (`broker` profile)

Command:
```bash
docker compose exec api python scripts/load_test.py --scenario pay --rate 100 --seconds 60