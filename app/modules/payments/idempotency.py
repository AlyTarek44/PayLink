from app.core.errors import ConflictError


class InMemoryIdempotencyStore:
    """In-memory store mapping idempotency keys to payment references."""

    def __init__(self) -> None:
        self._records: dict[str, tuple[str, str]] = {}

    def get(self, idempotency_key: str, request_hash: str) -> str | None:
        """Return the existing payment reference for a key, or raise on hash mismatch."""
        record = self._records.get(idempotency_key)
        if record is None:
            return None

        saved_hash, payment_reference = record
        if saved_hash != request_hash:
            raise ConflictError(
                f"Idempotency key '{idempotency_key}' was already used with a different request"
            )
        return payment_reference

    def save(self, idempotency_key: str, request_hash: str, payment_reference: str) -> None:
        """Save a new idempotency key mapping."""
        self._records[idempotency_key] = (request_hash, payment_reference)
