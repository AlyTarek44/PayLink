# ADR-4: Event-driven Notifications and Reconciliation through Redis Streams

- **Status:** Accepted
- **Date:** 2026-12-17
- **Owner:** Person D

## Context

Phase 1 publishes payment events in process (Observer pattern): `NotificationPublisher` calls
each subscriber after the payment commits. Two jobs do not belong on the payment request:
sending SMS and push (slow, and the providers go down: hard case 5) and reconciliation
(a whole settlement file at once). The brief asks to evolve both through a message broker or
event bus running in docker compose. Payments (Person B) must not change: it calls
`NotificationPort.publish(event_name, payload)`.

## Options

| | A. Keep in-process Observer | B. Redis Streams | C. RabbitMQ | D. Kafka |
|---|---|---|---|---|
| Payment request affected by a slow SMS provider | Yes (retries happen in the request thread unless threaded) | No | No | No |
| Survives a worker restart | No: events published while the process is down are lost | Yes: stream is persisted in Redis until acknowledged | Yes (durable queues) | Yes |
| Delivery guarantee | Exactly once, but only while up | At least once (consumer groups, ack after success, reclaim stale) | At least once | At least once |
| Fan-out to two consumers (notifications, reconciliation) | Yes | Yes: one consumer group each | Yes: needs exchanges and bindings | Yes |
| Extra containers and memory | 0 | 1 (`redis:7-alpine`, small; measured in `docs/memory-measurements.md`) | 1 (Erlang VM, heavier than Redis) | 1-2 (JVM, heaviest) |
| Learning and code cost for this team | Lowest | Small: `XADD`, `XREADGROUP`, `XACK` (about 60 lines in `app/broker/bus.py`) | Medium | High |
| Fits a laptop deployment | Yes | Yes | Yes | Heavy |

## Decision

**Option B, Redis Streams, behind a compose profile.**

- `RedisEventBus.publish` has the same signature as `NotificationPort.publish`; the factory
  (`app/broker/factory.py`) picks in-process or Redis from `EVENT_BUS`, so Payments is unchanged.
- One consumer group per consumer (`notifications`, `reconciliation`): each receives every event.
- A message is acknowledged only after its handler succeeds; `claim_stale` takes over messages
  from a crashed worker. Delivery is at least once, so consumers deduplicate by `event_id`
  (a unique `(event_id, channel)` constraint in the `notification` table).
- Retries of failed SMS use the same worker (`process_retries`, 3 retries then UNDELIVERED).
- Default stack stays lean (`api`, `db`, `mock-billers`); `docker compose --profile broker`
  adds `redis`, `notifications-worker` and `reconciliation-worker`.

## Consequences

- Good: an SMS outage or a large settlement file never slows payments; workers restart without
  losing events; the choice can be reversed by changing one environment variable.
- Bad: one more moving part; events published after commit can still be lost if the API
  process dies between commit and `XADD` (no outbox). Accepted for this project; the fix is a
  transactional outbox table, noted as future work.
- Memory cost of the broker profile is measured with `scripts/measure_memory.sh` and recorded
  in `docs/memory-measurements.md`.
