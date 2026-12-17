"""Event bus on Redis Streams (the message broker of Phase 2).

``RedisEventBus.publish`` has the same signature as ``NotificationPort.publish``, so Payments
publishes to the broker exactly as it would to the in-process publisher. Each consumer group
(notifications, reconciliation) receives every event; inside a group each event goes to one
consumer. A message is acknowledged only after its handler succeeds; unacknowledged messages
are re-delivered with ``claim_stale``. Delivery is therefore at-least-once, and consumers
deduplicate by ``event_id``.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

from redis import Redis
from redis.exceptions import ResponseError

log = logging.getLogger("paylink.broker")

STREAM = "paylink.events"

Handler = Callable[[str, dict[str, Any]], None]


class RedisEventBus:
    def __init__(self, client: Redis, stream: str = STREAM) -> None:
        self._redis = client
        self._stream = stream

    # ---- producer ---------------------------------------------------------------------
    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        body = json.dumps(payload, default=str)  # Decimal and datetime become strings
        self._redis.xadd(self._stream, {"event": event_name, "payload": body})

    # ---- consumers --------------------------------------------------------------------
    def consume(
        self,
        group: str,
        consumer: str,
        handler: Handler,
        count: int = 10,
        block_ms: int | None = None,
    ) -> int:
        """Read up to ``count`` new events for the group and handle them. Returns how many."""
        self._ensure_group(group)
        response = self._redis.xreadgroup(
            group, consumer, {self._stream: ">"}, count=count, block=block_ms
        )
        messages = response[0][1] if response else []
        return sum(
            self._handle(group, message_id, fields, handler) for message_id, fields in messages
        )

    def claim_stale(
        self,
        group: str,
        consumer: str,
        handler: Handler,
        min_idle_ms: int = 30_000,
        count: int = 10,
    ) -> int:
        """Take over messages another consumer read but never acknowledged, and handle them."""
        self._ensure_group(group)
        result = self._redis.xautoclaim(
            self._stream, group, consumer, min_idle_time=min_idle_ms, start_id="0-0", count=count
        )
        return sum(self._handle(group, mid, fields, handler) for mid, fields in result[1])

    # ---- internals --------------------------------------------------------------------
    def _ensure_group(self, group: str) -> None:
        try:
            self._redis.xgroup_create(self._stream, group, id="0", mkstream=True)
        except ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise

    def _handle(self, group: str, message_id: str, fields: dict[str, str], handler: Handler) -> int:
        try:
            handler(fields["event"], json.loads(fields["payload"]))
        except Exception:  # noqa: BLE001 - leave it pending so it is retried later
            log.exception("Handler failed for %s; message stays pending", message_id)
            return 0
        self._redis.xack(self._stream, group, message_id)
        return 1
