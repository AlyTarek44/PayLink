"""Process entry point for the broker workers.

    python -m app.broker.run notifications
    python -m app.broker.run reconciliation
    python -m app.broker.run retry-scheduler

Environment: ``REDIS_URL`` (default redis://redis:6379/0) and ``DATABASE_URL``.
"""

import logging
import os
import sys
from datetime import UTC, datetime

from redis import Redis

from app.broker.bus import RedisEventBus
from app.broker.workers import NotificationsWorker, ReconciliationWorker
from app.core.database import get_session_factory
from app.modules.billers.config import load_biller_settings
from app.modules.billers.repositories import SqlRetryAttemptRepository
from app.modules.billers.retry_worker import build_retry_schedule


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if len(argv) != 1 or argv[0] not in {"notifications", "reconciliation", "retry-scheduler"}:
        print(
            "usage: python -m app.broker.run notifications|reconciliation|retry-scheduler",
            file=sys.stderr,
        )
        return 2
    redis = Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), decode_responses=True)
    bus = RedisEventBus(redis)
    factory = get_session_factory()
    if argv[0] == "notifications":
        NotificationsWorker(bus, factory).run_forever()
    elif argv[0] == "reconciliation":
        ReconciliationWorker(bus, factory).run_forever()
    else:
        settings = load_biller_settings()

        def _handle_event(event_name: str, payload: dict) -> None:
            if event_name != "PAYMENT_PROCESSING" or payload.get("state") != "Unknown":
                return
            ref = str(payload.get("payment_reference", "")).strip()
            biller_code = str(payload.get("biller_code", "TOPUPNET")).strip().upper()
            if not ref or biller_code == "NETCO":
                return
            raw_occurred = payload.get("occurred_at")
            unknown_at = (
                datetime.fromisoformat(str(raw_occurred)) if raw_occurred else datetime.now(UTC)
            )
            schedule = build_retry_schedule(unknown_at, settings.retry_delays_seconds)
            with factory() as db:
                SqlRetryAttemptRepository(db).create_attempts(ref, schedule)

        bus.consume_forever(group="biller-retries", handler=_handle_event)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
