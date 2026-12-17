"""Process entry point for the broker workers.

    python -m app.broker.run notifications
    python -m app.broker.run reconciliation

Environment: ``REDIS_URL`` (default redis://redis:6379/0) and ``DATABASE_URL``.
"""

import logging
import os
import sys

from redis import Redis

from app.broker.bus import RedisEventBus
from app.broker.workers import NotificationsWorker, ReconciliationWorker
from app.core.database import get_session_factory


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if len(argv) != 1 or argv[0] not in {"notifications", "reconciliation"}:
        print("usage: python -m app.broker.run notifications|reconciliation", file=sys.stderr)
        return 2
    redis = Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), decode_responses=True)
    bus = RedisEventBus(redis)
    factory = get_session_factory()
    if argv[0] == "notifications":
        NotificationsWorker(bus, factory).run_forever()
    else:
        ReconciliationWorker(bus, factory).run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
