import pytest

from app.core.errors import ConflictError
from app.modules.payments.idempotency import InMemoryIdempotencyStore


def test_new_key_returns_none():
    store = InMemoryIdempotencyStore()
    assert store.get("key-1", "hash-a") is None


def test_same_key_same_hash_returns_existing_reference():
    store = InMemoryIdempotencyStore()
    store.save("key-1", "hash-a", "PAY-001")
    assert store.get("key-1", "hash-a") == "PAY-001"


def test_same_key_different_hash_raises_conflict():
    store = InMemoryIdempotencyStore()
    store.save("key-1", "hash-a", "PAY-001")
    with pytest.raises(ConflictError):
        store.get("key-1", "hash-b")
