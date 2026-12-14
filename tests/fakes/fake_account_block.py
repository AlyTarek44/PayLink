"""In-memory account blocking fake for payment tests."""

from datetime import datetime


class FakeAccountBlock:
    """In-memory account blocker for tests."""

    def __init__(self) -> None:
        """Initialize an empty account block map."""
        self.blocks: dict[int, tuple[str, datetime]] = {}
        self._should_fail = False

    def fail_next(self) -> None:
        """Make the next account block operation fail."""
        self._should_fail = True

    def block_account(
        self,
        account_id: int,
        reason: str,
        blocked_until: datetime,
    ) -> None:
        """Store a block for an account."""
        if self._should_fail:
            self._should_fail = False
            raise RuntimeError("Account blocking failed")
        self.blocks[account_id] = (reason, blocked_until)

    def is_blocked(self, account_id: int, now: datetime) -> bool:
        """Return whether the account block is still active."""
        block = self.blocks.get(account_id)
        return block is not None and block[1] > now
