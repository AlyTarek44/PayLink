"""In-memory notification fake for payment tests."""


class FakeNotifications:
    """In-memory notification publisher for tests."""

    def __init__(self) -> None:
        """Initialize an empty event list."""
        self.events: list[tuple[str, dict[str, object]]] = []
        self._should_fail = False

    def fail_next(self) -> None:
        """Make the next publish call fail."""
        self._should_fail = True

    def publish(
        self,
        event_name: str,
        payload: dict[str, object],
    ) -> None:
        """Store a published event."""
        if self._should_fail:
            self._should_fail = False
            raise RuntimeError("Notification publishing failed")
        self.events.append((event_name, payload))

    def names(self) -> list[str]:
        """Return the published event names in order."""
        return [event_name for event_name, _ in self.events]
