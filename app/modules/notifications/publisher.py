"""Subject of the Observer pattern.

Payment Processing depends only on ``NotificationPort.publish`` (see payments/ports.py); this
class implements it. Observers (the notification service, the reconciliation feed, ...) subscribe
without Payments knowing about them. An observer that raises never affects the others or the
caller: a broken SMS provider must not undo a payment (hard case 5).
"""

import logging
from typing import Protocol

log = logging.getLogger("paylink.notifications")


class EventObserver(Protocol):
    def on_event(self, event_name: str, payload: dict[str, object]) -> None: ...


class NotificationPublisher:
    def __init__(self) -> None:
        self._observers: list[EventObserver] = []

    def subscribe(self, observer: EventObserver) -> None:
        self._observers.append(observer)

    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        for observer in list(self._observers):
            try:
                observer.on_event(event_name, payload)
            except Exception:  # noqa: BLE001 - observers are isolated by design
                log.exception("Observer %r failed on %s", observer, event_name)
