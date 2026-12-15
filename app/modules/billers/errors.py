class BillerError(Exception):
    """Base exception for biller integration errors."""


class BillerInquiryRejectedError(BillerError):
    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"{error_code}: {message}" if message else error_code)


class BillerUnavailableError(BillerError):
    """Raised when a biller cannot be reached or fails transiently during inquiry."""


class InquiryNotSupportedError(BillerError):
    """Raised when a biller does not support live bill inquiries."""


class StatusQueryNotSupportedError(BillerError):
    """Raised when a biller does not support live payment status re-queries."""


class UnknownBillerError(BillerError):
    """Raised when no adapter is registered for the requested biller code."""


class UnsupportedBillerVersionError(BillerError):
    """Raised when an unsupported API version is configured for a biller."""
