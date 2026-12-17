import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.errors import BillerError
from app.modules.billers.types import BillerResponse, BillerResult

logger = logging.getLogger(__name__)

AdapterFor = Callable[[str], BillerAdapter]
ApplyBillerResult = Callable[[str, BillerResponse], Any]


@dataclass(frozen=True)
class DueRetry:
    retry_attempt_id: int
    payment_reference: str
    biller_code: str
    attempt_number: int


class RetryAttemptRepository(Protocol):
    def create_attempts(self, payment_reference: str, scheduled_times: list[datetime]) -> None: ...

    def find_due(self, now: datetime) -> list[DueRetry]: ...

    def record_result(self, retry_attempt_id: int, result: BillerResult) -> None: ...


@dataclass(frozen=True)
class RequeryOutcome:
    payment_reference: str
    attempt_number: int
    result: BillerResult
    applied: bool


class RequeryPaymentCommand:
    def __init__(
        self,
        due: DueRetry,
        adapter_for: AdapterFor,
        repository: RetryAttemptRepository,
        apply_biller_result: ApplyBillerResult,
    ) -> None:
        self._due = due
        self._adapter_for = adapter_for
        self._repository = repository
        self._apply_biller_result = apply_biller_result

    def execute(self) -> RequeryOutcome:
        try:
            adapter = self._adapter_for(self._due.biller_code)
            response = adapter.query_status(self._due.payment_reference)
        except BillerError:
            logger.warning(
                "Biller error during requery for payment_reference=%s; treating as NO_ANSWER",
                self._due.payment_reference,
            )
            self._repository.record_result(self._due.retry_attempt_id, BillerResult.NO_ANSWER)
            return RequeryOutcome(
                payment_reference=self._due.payment_reference,
                attempt_number=self._due.attempt_number,
                result=BillerResult.NO_ANSWER,
                applied=False,
            )

        if response.result in {BillerResult.CONFIRMED, BillerResult.REFUSED}:
            # Apply before recording so a failed apply leaves the retry row open.
            self._apply_biller_result(self._due.payment_reference, response)
            self._repository.record_result(self._due.retry_attempt_id, response.result)
            return RequeryOutcome(
                payment_reference=self._due.payment_reference,
                attempt_number=self._due.attempt_number,
                result=response.result,
                applied=True,
            )

        self._repository.record_result(self._due.retry_attempt_id, BillerResult.NO_ANSWER)
        return RequeryOutcome(
            payment_reference=self._due.payment_reference,
            attempt_number=self._due.attempt_number,
            result=BillerResult.NO_ANSWER,
            applied=False,
        )
