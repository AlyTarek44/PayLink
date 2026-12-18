import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from app.core.database import get_session_factory
from app.modules.billers.commands.requery_payment import (
    AdapterFor,
    ApplyBillerResult,
    RequeryOutcome,
    RequeryPaymentCommand,
    RetryAttemptRepository,
)
from app.modules.billers.config import load_biller_settings
from app.modules.billers.factory import BillerFactory
from app.modules.billers.repositories import SqlRetryAttemptRepository
from app.modules.payments.api import get_payment_service

logger = logging.getLogger(__name__)

_BILLERS_WITHOUT_STATUS_QUERY = frozenset({"NETCO"})


def _require_utc(dt: datetime, field_name: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return dt.astimezone(UTC)


def _default_clock() -> datetime:
    return datetime.now(UTC)


def _never_stop() -> bool:
    return False


def build_retry_schedule(unknown_at: datetime, delays_seconds: Sequence[int]) -> list[datetime]:
    base_time = _require_utc(unknown_at, "unknown_at")
    scheduled: list[datetime] = []
    cumulative_seconds = 0
    for delay in delays_seconds:
        cumulative_seconds += delay
        scheduled.append(base_time + timedelta(seconds=cumulative_seconds))
    return scheduled


class RetryWorker:
    def __init__(
        self,
        repository: RetryAttemptRepository,
        adapter_for: AdapterFor,
        apply_biller_result: ApplyBillerResult,
        delays_seconds: Sequence[int],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._adapter_for = adapter_for
        self._apply_biller_result = apply_biller_result
        self._delays_seconds = tuple(delays_seconds)
        self._clock = clock if clock is not None else _default_clock

    def schedule(
        self, payment_reference: str, biller_code: str, unknown_at: datetime
    ) -> list[datetime]:
        if biller_code.strip().upper() in _BILLERS_WITHOUT_STATUS_QUERY:
            return []
        scheduled_times = build_retry_schedule(unknown_at, self._delays_seconds)
        self._repository.create_attempts(payment_reference, scheduled_times)
        return scheduled_times

    def run_once(self, now: datetime | None = None) -> list[RequeryOutcome]:
        current_time = _require_utc(now if now is not None else self._clock(), "now")
        outcomes: list[RequeryOutcome] = []
        for due in self._repository.find_due(current_time):
            command = RequeryPaymentCommand(
                due=due,
                adapter_for=self._adapter_for,
                repository=self._repository,
                apply_biller_result=self._apply_biller_result,
            )
            try:
                outcomes.append(command.execute())
            except Exception:
                logger.error(
                    "Retry attempt failed for payment_reference=%s",
                    due.payment_reference,
                )
        return outcomes

    def run_forever(
        self,
        poll_interval_seconds: float,
        sleep: Callable[[float], None] = time.sleep,
        should_stop: Callable[[], bool] = _never_stop,
    ) -> None:
        while not should_stop():
            self.run_once()
            sleep(poll_interval_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = load_biller_settings()
    factory = BillerFactory(settings)
    session_factory = get_session_factory()

    def _apply_result(payment_reference: str, response) -> None:
        with session_factory() as db:
            service = get_payment_service(db)
            service.apply_biller_result(payment_reference, response)

    with session_factory() as repo_db:
        repository = SqlRetryAttemptRepository(repo_db)
        worker = RetryWorker(
            repository=repository,
            adapter_for=factory.for_biller_code,
            apply_biller_result=_apply_result,
            delays_seconds=settings.retry_delays_seconds,
        )
        worker.run_forever(poll_interval_seconds=15.0)
