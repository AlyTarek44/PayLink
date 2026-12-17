"""NotificationService: an observer that turns payment events into customer messages.

Delivery rules (FR-22, FR-23):
- PAYMENT_PROCESSING -> push; PAYMENT_COMPLETED / PAYMENT_FAILED -> SMS and push.
- A first attempt is made immediately. If it fails the notification stays PENDING and
  ``process_retries`` retries it; after the 3rd failed retry it becomes UNDELIVERED.
- Events are deduplicated by ``event_id`` (unique per channel in the database).
The service commits its own work: events are published after the payment has committed.
"""

import logging
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.accounts.models import Account
from app.modules.notifications.models import (
    PENDING,
    PUSH,
    SENT,
    SMS,
    UNDELIVERED,
    MessageTemplate,
    Notification,
)
from app.modules.notifications.providers import ChannelProvider, DeliveryError

log = logging.getLogger("paylink.notifications")

MAX_RETRIES = 3

CHANNELS_BY_EVENT: dict[str, tuple[str, ...]] = {
    "PAYMENT_PROCESSING": (PUSH,),
    "PAYMENT_COMPLETED": (SMS, PUSH),
    "PAYMENT_FAILED": (SMS, PUSH),
}

DEFAULT_TEMPLATES: dict[str, str] = {
    "PAYMENT_PROCESSING": "PayLink: your payment {payment_reference} is being processed.",
    "PAYMENT_COMPLETED": (
        "PayLink: payment {payment_reference} of {total} EGP completed (fee {fee} EGP)."
    ),
    "PAYMENT_FAILED": "PayLink: payment {payment_reference} failed. Reason: {failure_reason}.",
}


class NotificationService:
    def __init__(self, session: Session, providers: Mapping[str, ChannelProvider]) -> None:
        self._session = session
        self._providers = providers

    # ---- Observer ---------------------------------------------------------------------
    def on_event(self, event_name: str, payload: dict[str, object]) -> None:
        channels = CHANNELS_BY_EVENT.get(event_name)
        if channels is None:
            return
        event_id = str(payload["event_id"])
        created: list[Notification] = []
        for channel in channels:
            if self._exists(event_id, channel):
                continue
            created.append(self._create(event_name, event_id, channel, payload))
        self._session.commit()
        for notification in created:
            self._attempt(notification)
        self._session.commit()

    # ---- retries ----------------------------------------------------------------------
    def process_retries(self) -> int:
        """Run one retry round over PENDING notifications that already had a first attempt.

        Returns the number of notifications retried. Called periodically by the worker.
        """
        pending = self._session.scalars(
            select(Notification).where(Notification.status == PENDING).order_by(Notification.id)
        ).all()
        for notification in pending:
            notification.retry_count += 1
            self._attempt(notification, is_retry=True)
        self._session.commit()
        return len(pending)

    # ---- internals --------------------------------------------------------------------
    def _exists(self, event_id: str, channel: str) -> bool:
        return (
            self._session.scalar(
                select(Notification.id).where(
                    Notification.event_id == event_id, Notification.channel == channel
                )
            )
            is not None
        )

    def _create(
        self, event_name: str, event_id: str, channel: str, payload: dict[str, object]
    ) -> Notification:
        template = self._session.scalar(
            select(MessageTemplate).where(
                MessageTemplate.event == event_name, MessageTemplate.channel == channel
            )
        )
        body = template.body if template else DEFAULT_TEMPLATES[event_name]
        values = {key: ("" if value is None else value) for key, value in payload.items()}
        values.setdefault("failure_reason", "")
        notification = Notification(
            account_id=int(payload["customer_id"]),  # type: ignore[arg-type]
            template_id=template.id if template else None,
            event_id=event_id,
            event=event_name,
            payment_reference=str(payload["payment_reference"]),
            channel=channel,
            message=body.format_map(values),
            status=PENDING,
            retry_count=0,
        )
        self._session.add(notification)
        self._session.flush()
        return notification

    def _recipient(self, notification: Notification) -> str | None:
        account = self._session.get(Account, notification.account_id)
        if account is None:
            return None
        if notification.channel == SMS:
            return account.phone
        return f"account:{account.id}"  # push is addressed to the account's device token

    def _attempt(self, notification: Notification, *, is_retry: bool = False) -> None:
        recipient = self._recipient(notification)
        provider = self._providers.get(notification.channel)
        if recipient is None or provider is None:
            notification.status = UNDELIVERED  # nothing to retry: no address or no provider
            return
        try:
            provider.send(recipient, notification.message)
        except DeliveryError as error:
            log.warning("%s delivery failed (%s)", notification.channel, error)
            if is_retry and notification.retry_count >= MAX_RETRIES:
                notification.status = UNDELIVERED
            return
        except Exception:  # noqa: BLE001 - a provider bug is treated like an outage
            log.exception("Unexpected %s provider error", notification.channel)
            if is_retry and notification.retry_count >= MAX_RETRIES:
                notification.status = UNDELIVERED
            return
        notification.status = SENT
