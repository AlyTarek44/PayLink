"""In-memory catalog fake for payment tests."""

from app.modules.payments.types import BillerService


class ServiceNotFoundError(LookupError):
    """Raised when a service code is not registered."""


class FakeCatalog:
    """In-memory service catalog for tests."""

    def __init__(self) -> None:
        """Initialize an empty service catalog."""
        self._services: dict[str, BillerService] = {}

    def add_service(self, service_code: str, service_id: int) -> None:
        """Register a service by its code."""
        self._services[service_code] = BillerService(
            service_id=service_id,
            service_code=service_code,
        )

    def get_service(self, service_code: str) -> BillerService:
        """Return a registered service by its code."""
        try:
            return self._services[service_code]
        except KeyError as error:
            raise ServiceNotFoundError(service_code) from error
