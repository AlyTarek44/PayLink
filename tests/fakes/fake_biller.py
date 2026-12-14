"""In-memory biller fake for payment tests."""

from decimal import Decimal

from app.modules.payments.types import (
    BillerRequest,
    BillerResponse,
    BillerResult,
    BillInquiry,
)


class FakeBiller:
    """A small in-memory implementation of the biller gateway."""

    def __init__(self) -> None:
        self.requests: list[BillerRequest] = []
        self.late_results: dict[str, BillerResponse] = {}
        self._next_response = BillerResponse(result=BillerResult.CONFIRMED)

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        """Return the amount supplied with the inquiry."""
        return inquiry.amount_due

    def will_return(
        self,
        result: BillerResult,
        failure_reason: str | None = None,
        biller_txn_id: str | None = None,
    ) -> None:
        """Set the next payment response."""
        self._next_response = BillerResponse(
            result=result,
            biller_txn_id=biller_txn_id,
            failure_reason=failure_reason,
        )

    def will_time_out(self) -> None:
        """Set the next payment response to no answer without waiting."""
        self._next_response = BillerResponse(result=BillerResult.NO_ANSWER)

    def late_result(self, reference: str, result: BillerResult) -> None:
        """Set the status response for a payment reference."""
        self.late_results[reference] = BillerResponse(result=result)

    def pay(self, request: BillerRequest) -> BillerResponse:
        """Record a request and return the configured next response."""
        self.requests.append(request)
        response = self._next_response
        self._next_response = BillerResponse(result=BillerResult.CONFIRMED)
        return response

    def query_status(self, reference: str) -> BillerResponse:
        """Return a configured late result or no answer."""
        return self.late_results.get(reference, BillerResponse(result=BillerResult.NO_ANSWER))
