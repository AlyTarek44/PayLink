from datetime import datetime
from decimal import Decimal
from typing import Protocol

from app.modules.billers.types import BillerRequest, BillerResponse
from app.modules.billers.types import BillInquiry as BillerGatewayInquiry

from .types import BillerService, Hold


class WalletPort(Protocol):
    """Operations provided by Accounts and Wallet."""

    def hold_funds(self, customer_id: int, payment_reference: str, amount: Decimal) -> Hold:
        """Reserve funds for a payment."""
        ...

    def capture_hold(self, payment_reference: str) -> None:
        """Capture the reserved funds for a payment."""
        ...

    def release_hold(self, payment_reference: str, reason: str) -> None:
        """Release the reserved funds for a payment."""
        ...

    def transfer_commission(self, payment_reference: str, agent_id: int, amount: Decimal) -> None:
        """Transfer the payment commission to an agent."""
        ...

    def credit_fee_income(self, payment_reference: str, amount: Decimal) -> None:
        """Credit fee income for a payment."""
        ...


class FeePort(Protocol):
    """Fee and commission calculations provided by the fee service."""

    def calculate_fee(self, service_id: int, amount: Decimal, at: datetime) -> Decimal:
        """Calculate the fee for a service and amount at a given time."""
        ...

    def calculate_commission(self, fee: Decimal) -> Decimal:
        """Calculate commission from a fee."""
        ...


class CatalogPort(Protocol):
    """Service catalog operations used by payments."""

    def get_service(self, service_code: str) -> BillerService:
        """Look up a biller service by its code."""
        ...


class AccountBlockPort(Protocol):
    """Account blocking operations used by payments."""

    def block_account(self, account_id: int, reason: str, blocked_until: datetime) -> None:
        """Block an account until the given time."""
        ...


class NotificationPort(Protocol):
    """Notification publishing operations used by payments."""

    def publish(self, event_name: str, payload: dict[str, object]) -> None:
        """Publish a named event with its payload."""
        ...


class BillerGateway(Protocol):
    """Operations provided by a biller adapter."""

    def inquire(self, inquiry: BillerGatewayInquiry) -> Decimal:
        """Inquire about the amount due for a bill."""
        ...

    def pay(self, request: BillerRequest) -> BillerResponse:
        """Submit a bill payment request."""
        ...

    def query_status(self, reference: str) -> BillerResponse:
        """Query a bill payment by its reference."""
        ...
