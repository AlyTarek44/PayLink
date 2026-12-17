"""Channel providers (the external SMS / push / email services) behind one small interface."""

import logging
from typing import Protocol

log = logging.getLogger("paylink.notifications")


class DeliveryError(Exception):
    """Raised by a provider when a message could not be delivered."""


class ChannelProvider(Protocol):
    def send(self, recipient: str, message: str) -> None:
        """Deliver ``message`` to ``recipient`` or raise DeliveryError."""
        ...


class LoggingProvider:
    """Simulated provider: logs the message. ``down=True`` simulates an outage."""

    def __init__(self, channel: str, down: bool = False) -> None:
        self.channel = channel
        self.down = down

    def send(self, recipient: str, message: str) -> None:
        if self.down:
            raise DeliveryError(f"{self.channel} provider is down")
        log.info("[%s] to=%s message=%s", self.channel, recipient, message)
