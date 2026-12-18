from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.commands.requery_payment import DueRetry, RequeryPaymentCommand
from app.modules.billers.errors import (
    BillerError,
    StatusQueryNotSupportedError,
    UnknownBillerError,
)
from app.modules.billers.retry_worker import RetryWorker, build_retry_schedule
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry

T0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)


class FakeAdapter(BillerAdapter):
    def __init__(
        self,
        response: BillerResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self._response = response
        self._error = error
        self.queried_references: list[str] = []

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        raise AssertionError("inquire should not be called by requery logic")

    def pay(self, request: BillerRequest) -> BillerResponse:
        raise AssertionError("pay should not be called by requery logic")

    def query_status(self, reference: str) -> BillerResponse:
        self.queried_references.append(reference)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


class FakeRetryRepository:
    def __init__(
        self,
        due: list[DueRetry] | None = None,
        scheduled_at: dict[int, datetime] | None = None,
        default_biller_code: str = "ELECTROCO",
    ) -> None:
        self.due: list[DueRetry] = list(due) if due is not None else []
        self.scheduled_at: dict[int, datetime] = (
            dict(scheduled_at) if scheduled_at is not None else {}
        )
        self.results: dict[int, BillerResult] = {}
        self.created_attempts: dict[str, list[datetime]] = {}
        self._default_biller_code = default_biller_code
        self._next_id = max((row.retry_attempt_id for row in self.due), default=0) + 1
        for row in self.due:
            self.scheduled_at.setdefault(row.retry_attempt_id, datetime.min.replace(tzinfo=UTC))

    def create_attempts(self, payment_reference: str, scheduled_times: list[datetime]) -> None:
        if payment_reference in self.created_attempts:
            return
        self.created_attempts[payment_reference] = list(scheduled_times)
        for attempt_number, scheduled_time in enumerate(scheduled_times, start=1):
            attempt_id = self._next_id
            self._next_id += 1
            self.due.append(
                DueRetry(
                    retry_attempt_id=attempt_id,
                    payment_reference=payment_reference,
                    biller_code=self._default_biller_code,
                    attempt_number=attempt_number,
                )
            )
            self.scheduled_at[attempt_id] = scheduled_time

    def find_due(self, now: datetime) -> list[DueRetry]:
        return [
            row
            for row in self.due
            if row.retry_attempt_id not in self.results
            and self.scheduled_at[row.retry_attempt_id] <= now
        ]

    def record_result(self, retry_attempt_id: int, result: BillerResult) -> None:
        self.results[retry_attempt_id] = result


def test_build_retry_schedule_default_cumulative_delays() -> None:
    times = build_retry_schedule(T0, [60, 300, 900])
    assert times == [
        T0 + timedelta(minutes=1),
        T0 + timedelta(minutes=6),
        T0 + timedelta(minutes=21),
    ]


def test_build_retry_schedule_custom_delays() -> None:
    times = build_retry_schedule(T0, [10, 20, 45])
    assert times == [
        T0 + timedelta(seconds=10),
        T0 + timedelta(seconds=30),
        T0 + timedelta(seconds=75),
    ]


def test_netco_gets_no_retry_rows() -> None:
    repo = FakeRetryRepository()
    worker = RetryWorker(
        repository=repo,
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.NO_ANSWER)),
        apply_biller_result=lambda ref, response: None,
        delays_seconds=(60, 300, 900),
    )

    scheduled = worker.schedule("PAY-2026-000001", "NETCO", T0)

    assert scheduled == []
    assert repo.due == []
    assert repo.created_attempts == {}


def test_schedule_is_idempotent_for_existing_reference() -> None:
    repo = FakeRetryRepository()
    worker = RetryWorker(
        repository=repo,
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.NO_ANSWER)),
        apply_biller_result=lambda ref, response: None,
        delays_seconds=(60, 300, 900),
    )

    first = worker.schedule("PAY-2026-000001", "ELECTROCO", T0)
    worker.schedule("PAY-2026-000001", "ELECTROCO", T0 + timedelta(seconds=30))

    assert len(first) == 3
    assert len(repo.due) == 3


@pytest.mark.parametrize("final_result", [BillerResult.CONFIRMED, BillerResult.REFUSED])
def test_final_result_applies_once_and_records(final_result: BillerResult) -> None:
    repo = FakeRetryRepository([DueRetry(1, "PAY-2026-000002", "ELECTROCO", 1)])
    events: list[str] = []
    applied: list[tuple[str, BillerResponse]] = []
    response = BillerResponse(result=final_result, biller_txn_id="EC-123")

    def fake_apply(ref: str, resp: BillerResponse) -> None:
        events.append("apply")
        assert repo.results == {}
        applied.append((ref, resp))

    def recording_adapter(code: str) -> BillerAdapter:
        events.append("query")
        return FakeAdapter(response)

    command = RequeryPaymentCommand(
        due=repo.due[0],
        adapter_for=recording_adapter,
        repository=repo,
        apply_biller_result=fake_apply,
    )

    outcome = command.execute()

    assert events == ["query", "apply"]
    assert outcome.payment_reference == "PAY-2026-000002"
    assert outcome.attempt_number == 1
    assert outcome.result is final_result
    assert outcome.applied is True
    assert applied == [("PAY-2026-000002", response)]
    assert repo.results == {1: final_result}


@pytest.mark.parametrize("non_final_result", [BillerResult.NO_ANSWER, BillerResult.ACCEPTED])
def test_no_answer_and_accepted_are_recorded_and_never_applied(
    non_final_result: BillerResult,
) -> None:
    repo = FakeRetryRepository([DueRetry(1, "PAY-2026-000003", "AQUACO", 1)])
    applied: list[str] = []
    command = RequeryPaymentCommand(
        due=repo.due[0],
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=non_final_result)),
        repository=repo,
        apply_biller_result=lambda ref, response: applied.append(ref),
    )

    outcome = command.execute()

    assert outcome.result is BillerResult.NO_ANSWER
    assert outcome.applied is False
    assert applied == []
    assert repo.results == {1: BillerResult.NO_ANSWER}


@pytest.mark.parametrize(
    "error",
    [
        BillerError("transient failure"),
        StatusQueryNotSupportedError("not supported"),
    ],
)
def test_biller_error_from_adapter_counts_as_no_answer(error: BillerError) -> None:
    repo = FakeRetryRepository([DueRetry(1, "PAY-2026-000004", "TOPUPNET", 1)])
    applied: list[str] = []
    command = RequeryPaymentCommand(
        due=repo.due[0],
        adapter_for=lambda code: FakeAdapter(error=error),
        repository=repo,
        apply_biller_result=lambda ref, response: applied.append(ref),
    )

    outcome = command.execute()

    assert outcome.result is BillerResult.NO_ANSWER
    assert outcome.applied is False
    assert applied == []
    assert repo.results == {1: BillerResult.NO_ANSWER}


def test_unknown_biller_error_from_factory_counts_as_no_answer() -> None:
    repo = FakeRetryRepository([DueRetry(1, "PAY-2026-000005", "GHOST", 1)])
    applied: list[str] = []

    def fail_factory(code: str) -> BillerAdapter:
        raise UnknownBillerError(f"Unknown biller: {code}")

    command = RequeryPaymentCommand(
        due=repo.due[0],
        adapter_for=fail_factory,
        repository=repo,
        apply_biller_result=lambda ref, response: applied.append(ref),
    )

    outcome = command.execute()

    assert outcome.result is BillerResult.NO_ANSWER
    assert outcome.applied is False
    assert applied == []
    assert repo.results == {1: BillerResult.NO_ANSWER}


def test_apply_failure_leaves_row_open_and_propagates() -> None:
    repo = FakeRetryRepository([DueRetry(1, "PAY-2026-000006", "ELECTROCO", 1)])

    def exploding_apply(ref: str, response: BillerResponse) -> None:
        raise RuntimeError("database write failed")

    command = RequeryPaymentCommand(
        due=repo.due[0],
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.CONFIRMED)),
        repository=repo,
        apply_biller_result=exploding_apply,
    )

    with pytest.raises(RuntimeError, match="database write failed"):
        command.execute()

    assert repo.results == {}
    assert repo.find_due(T0) == [repo.due[0]]


def test_run_once_only_handles_rows_due_at_now() -> None:
    due_now = DueRetry(1, "PAY-2026-000007", "ELECTROCO", 1)
    due_later = DueRetry(2, "PAY-2026-000008", "ELECTROCO", 1)
    repo = FakeRetryRepository(
        due=[due_now, due_later],
        scheduled_at={
            1: T0 + timedelta(seconds=60),
            2: T0 + timedelta(seconds=360),
        },
    )
    applied: list[str] = []
    worker = RetryWorker(
        repository=repo,
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.CONFIRMED)),
        apply_biller_result=lambda ref, response: applied.append(ref),
        delays_seconds=(60, 300, 900),
    )

    outcomes = worker.run_once(now=T0 + timedelta(seconds=60))

    assert [outcome.payment_reference for outcome in outcomes] == ["PAY-2026-000007"]
    assert applied == ["PAY-2026-000007"]
    assert repo.results == {1: BillerResult.CONFIRMED}
    assert repo.find_due(T0 + timedelta(seconds=60)) == []
    assert repo.find_due(T0 + timedelta(seconds=360)) == [due_later]


def test_unknown_payment_is_never_refunded_after_three_no_answers() -> None:
    repo = FakeRetryRepository()
    applied: list[str] = []
    worker = RetryWorker(
        repository=repo,
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.NO_ANSWER)),
        apply_biller_result=lambda ref, response: applied.append(ref),
        delays_seconds=(60, 300, 900),
    )

    worker.schedule("PAY-2026-000009", "ELECTROCO", T0)

    assert worker.run_once(now=T0 + timedelta(seconds=59)) == []
    first = worker.run_once(now=T0 + timedelta(seconds=60))
    second = worker.run_once(now=T0 + timedelta(seconds=360))
    third = worker.run_once(now=T0 + timedelta(seconds=1260))
    fourth = worker.run_once(now=T0 + timedelta(hours=1))

    assert [o.attempt_number for o in first + second + third] == [1, 2, 3]
    assert fourth == []
    assert applied == []
    assert repo.results == {
        1: BillerResult.NO_ANSWER,
        2: BillerResult.NO_ANSWER,
        3: BillerResult.NO_ANSWER,
    }
    assert repo.find_due(T0 + timedelta(days=1)) == []


def test_one_failing_row_does_not_stop_others(caplog: pytest.LogCaptureFixture) -> None:
    repo = FakeRetryRepository(
        due=[
            DueRetry(1, "PAY-2026-000010", "ELECTROCO", 1),
            DueRetry(2, "PAY-2026-000011", "ELECTROCO", 1),
        ]
    )
    applied: list[str] = []

    def flaky_apply(ref: str, response: BillerResponse) -> None:
        if ref == "PAY-2026-000010":
            raise RuntimeError("boom")
        applied.append(ref)

    worker = RetryWorker(
        repository=repo,
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.CONFIRMED)),
        apply_biller_result=flaky_apply,
        delays_seconds=(60, 300, 900),
    )

    outcomes = worker.run_once(now=T0)

    assert [outcome.payment_reference for outcome in outcomes] == ["PAY-2026-000011"]
    assert applied == ["PAY-2026-000011"]
    assert repo.results == {2: BillerResult.CONFIRMED}
    assert "PAY-2026-000010" in caplog.text
    assert "boom" not in caplog.text


def test_run_forever_uses_injected_sleep_and_stops() -> None:
    repo = FakeRetryRepository([DueRetry(1, "PAY-2026-000012", "ELECTROCO", 1)])
    sleeps: list[float] = []
    checks = iter([False, False, True])
    worker = RetryWorker(
        repository=repo,
        adapter_for=lambda code: FakeAdapter(BillerResponse(result=BillerResult.CONFIRMED)),
        apply_biller_result=lambda ref, response: None,
        delays_seconds=(60, 300, 900),
        clock=lambda: T0,
    )

    worker.run_forever(
        poll_interval_seconds=15.0,
        sleep=sleeps.append,
        should_stop=lambda: next(checks),
    )

    assert sleeps == [15.0, 15.0]
    assert repo.results == {1: BillerResult.CONFIRMED}


def test_main_wires_worker_and_runs_forever(monkeypatch) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.modules.billers import retry_worker

    engine = create_engine("sqlite:///:memory:")
    session_factory = sessionmaker(bind=engine)
    called: dict[str, object] = {}

    class _FakeFactory:
        def __init__(self, _settings) -> None:
            called["settings"] = _settings

        def for_biller_code(self, _code: str):
            raise AssertionError("not expected during startup wiring test")

    class _FakeWorker:
        def __init__(self, **kwargs) -> None:
            called["worker_kwargs"] = kwargs

        def run_forever(self, poll_interval_seconds: float) -> None:
            called["poll_interval_seconds"] = poll_interval_seconds

    monkeypatch.setattr(retry_worker, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(retry_worker, "BillerFactory", _FakeFactory)
    monkeypatch.setattr(retry_worker, "RetryWorker", _FakeWorker)

    retry_worker.main()

    assert called["poll_interval_seconds"] == 15.0
    assert called["worker_kwargs"]["delays_seconds"] == (60, 300, 900)
