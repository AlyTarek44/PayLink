"""Workers that consume the event stream: Notifications and Reconciliation.

Each worker is a separate process in docker compose (profile ``broker``). They share the
codebase and database with the API but run independently, so a slow SMS provider or a large
settlement file never slows payment requests.
"""

import logging
import os
import socket
import time
from collections.abc import Mapping
from datetime import date

from sqlalchemy.orm import Session, sessionmaker

from app.broker.bus import RedisEventBus
from app.core.errors import PayLinkError
from app.modules.catalog.models import Biller
from app.modules.notifications.models import PUSH, SMS
from app.modules.notifications.providers import ChannelProvider, LoggingProvider
from app.modules.notifications.service import CHANNELS_BY_EVENT, NotificationService
from app.modules.payments.api import get_payment_service
from app.modules.reconciliation.payment_resolver import PaymentServiceResolver
from app.modules.reconciliation.service import ReconciliationService
from app.modules.reconciliation.sql_gateway import SqlPaymentGateway

log = logging.getLogger("paylink.workers")

SETTLEMENT_EVENT = "SETTLEMENT_FILE_RECEIVED"


def _consumer_name() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


class NotificationsWorker:
    GROUP = "notifications"

    def __init__(
        self,
        bus: RedisEventBus,
        session_factory: sessionmaker[Session],
        providers: Mapping[str, ChannelProvider] | None = None,
    ) -> None:
        self._bus = bus
        self._factory = session_factory
        self._providers = providers or {SMS: LoggingProvider(SMS), PUSH: LoggingProvider(PUSH)}
        self._consumer = _consumer_name()

    def _handle(self, event_name: str, payload: dict) -> None:
        if event_name not in CHANNELS_BY_EVENT:
            return
        with self._factory() as session:
            NotificationService(session, self._providers).on_event(event_name, payload)

    def run_once(self, block_ms: int | None = None) -> int:
        self._bus.claim_stale(self.GROUP, self._consumer, self._handle)
        return self._bus.consume(self.GROUP, self._consumer, self._handle, block_ms=block_ms)

    def retry_round(self) -> int:
        with self._factory() as session:
            return NotificationService(session, self._providers).process_retries()

    def run_forever(self, retry_every_seconds: float = 30.0) -> None:
        last_retry = time.monotonic()
        while True:
            self.run_once(block_ms=2000)
            if time.monotonic() - last_retry >= retry_every_seconds:
                self.retry_round()
                last_retry = time.monotonic()


class ReconciliationWorker:
    GROUP = "reconciliation"

    def __init__(self, bus: RedisEventBus, session_factory: sessionmaker[Session]) -> None:
        self._bus = bus
        self._factory = session_factory
        self._consumer = _consumer_name()
        self._handled = 0

    def _handle(self, event_name: str, payload: dict) -> None:
        if event_name != SETTLEMENT_EVENT:
            return
        with self._factory() as session:
            biller = (
                session.query(Biller).filter(Biller.code == payload["biller_code"]).one_or_none()
            )
            if biller is None:
                log.error("Settlement event for unknown biller %s dropped", payload["biller_code"])
                return
            resolver = PaymentServiceResolver(get_payment_service(session))
            try:
                ReconciliationService(
                    session, payments=SqlPaymentGateway(session), resolver=resolver
                ).reconcile(
                    biller_id=biller.id,
                    business_date=date.fromisoformat(payload["business_date"]),
                    csv_text=payload["csv"],
                )
            except PayLinkError:
                log.exception("Settlement file rejected")  # a bad file is not retried forever
                session.rollback()
                return
            session.commit()
        self._handled += 1

    def run_once(self, block_ms: int | None = None) -> int:
        before = self._handled
        self._bus.claim_stale(self.GROUP, self._consumer, self._handle)
        self._bus.consume(self.GROUP, self._consumer, self._handle, block_ms=block_ms)
        return self._handled - before

    def run_forever(self) -> None:
        while True:
            self.run_once(block_ms=2000)
