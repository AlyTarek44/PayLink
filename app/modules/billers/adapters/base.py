from abc import ABC, abstractmethod
from decimal import Decimal

from app.modules.billers.types import BillerRequest, BillerResponse, BillInquiry


class BillerAdapter(ABC):
    @abstractmethod
    def inquire(self, inquiry: BillInquiry) -> Decimal:
        """Query the biller for an open balance or validate subscriber input."""

    @abstractmethod
    def pay(self, request: BillerRequest) -> BillerResponse:
        """Submit a payment request to the biller and return a normalized response."""

    @abstractmethod
    def query_status(self, reference: str) -> BillerResponse:
        """Re-query the biller for the current outcome of a payment reference."""
