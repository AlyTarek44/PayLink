"""Shared domain exceptions for PayLink."""


class PayLinkError(Exception):
    """Base domain error with a stable error code and HTTP status."""

    code: str = "PAYLINK_ERROR"
    status_code: int = 400

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class ValidationError(PayLinkError):
    """Raised when input or domain invariants are invalid."""

    code = "VALIDATION_ERROR"
    status_code = 422


class NotFoundError(PayLinkError):
    """Raised when a requested entity does not exist."""

    code = "NOT_FOUND"
    status_code = 404


class ConflictError(PayLinkError):
    """Raised when an operation conflicts with existing state."""

    code = "CONFLICT"
    status_code = 409


class InsufficientFundsError(PayLinkError):
    """Raised when a wallet cannot cover a hold or debit."""

    code = "INSUFFICIENT_FUNDS"
    status_code = 422


class AccountBlockedError(PayLinkError):
    """Raised when an operation is attempted on a blocked account."""

    code = "ACCOUNT_BLOCKED"
    status_code = 422


class AccountNotFoundError(NotFoundError):
    """Raised when an account ID does not exist."""

    code = "ACCOUNT_NOT_FOUND"


class WalletNotFoundError(NotFoundError):
    """Raised when a wallet does not exist for an account."""

    code = "WALLET_NOT_FOUND"


class HoldNotFoundError(NotFoundError):
    """Raised when a hold for a payment reference cannot be found."""

    code = "HOLD_NOT_FOUND"


class FeeRuleNotFoundError(NotFoundError):
    """Raised when no fee rule is configured for a service or category."""

    code = "FEE_RULE_NOT_FOUND"
