"""Chooses how events leave the application (``EVENT_BUS`` environment variable).

``inprocess`` (default): a NotificationPublisher with the NotificationService subscribed, in the
same process. ``redis``: events go to the Redis stream and the workers (compose profile
``broker``) deliver them. Payments only sees the ``NotificationPort`` either way.
"""

import os
from collections.abc import Mapping

from redis import Redis
from sqlalchemy.orm import Session

from app.broker.bus import RedisEventBus
from app.modules.notifications.models import PUSH, SMS
from app.modules.notifications.providers import ChannelProvider, LoggingProvider
from app.modules.notifications.publisher import NotificationPublisher
from app.modules.notifications.service import NotificationService
from app.modules.payments.ports import NotificationPort


def build_event_publisher(
    session: Session, providers: Mapping[str, ChannelProvider] | None = None
) -> NotificationPort:
    if os.getenv("EVENT_BUS", "inprocess").lower() == "redis":
        url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        return RedisEventBus(Redis.from_url(url, decode_responses=True))
    publisher = NotificationPublisher()
    providers = providers or {SMS: LoggingProvider(SMS), PUSH: LoggingProvider(PUSH)}
    publisher.subscribe(NotificationService(session, providers))
    return publisher
