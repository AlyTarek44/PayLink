"""Reconciliation (FR-26). Written first (TDD red step).

Hard case 7: the settlement file lists a payment PayLink has as Failed. The report must flag it
for support review (FAILED_BUT_IN_FILE); nothing is changed automatically.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.errors import ValidationError
from app.modules.catalog.service import CatalogService
from app.modules.reconciliation.models import ReconciliationDifference
from app.modules.reconciliation.parser import parse_settlement_csv
from app.modules.reconciliation.ports import PaymentSummary
from app.modules.reconciliation.service import ReconciliationService

DAY = date(2026, 12, 10)
HEADER = "payment_reference,amount,biller_reference,settled_at\n"


class FakePayments:
    """In-memory PaymentReader + UnknownResolver."""

    def __init__(self, payments: list[PaymentSummary]) -> None:
        self._payments = payments
        self.resolved: list[tuple[str, bool]] = []

    def payments_for(self, biller_id: int, business_date: date) -> list[PaymentSummary]:
        return [p for p in self._payments if p.biller_id == biller_id]

    def resolve_unknown(self, reference: str, completed: bool) -> None:
        self.resolved.append((reference, completed))


def _pay(ref, amount, state, biller_id=1):
    return PaymentSummary(ref, Decimal(amount), state, biller_id)


@pytest.fixture()
def session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = create_session_factory(engine)()
    CatalogService(db).add_biller(
        code="ELECTROCO",
        name="ElectroCo",
        services=[
            {"name": "Bill", "category": "ELECTRICITY", "min_amount": "1", "max_amount": "9"}
        ],
    )
    db.commit()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _differences(session):
    rows = session.scalars(select(ReconciliationDifference)).all()
    return sorted((d.difference_type, d.payment_reference) for d in rows)


def _run(session, payments, rows):
    csv_text = HEADER + "".join(f"{r}\n" for r in rows)
    fake = FakePayments(payments)
    service = ReconciliationService(session, payments=fake, resolver=fake)
    report = service.reconcile(biller_id=1, business_date=DAY, csv_text=csv_text)
    session.commit()
    return report, fake


def test_matching_file_produces_empty_report(session):
    report, _ = _run(
        session,
        [_pay("PAY-2026-000001", "350.00", "Completed")],
        ["PAY-2026-000001,350.00,EC-1,2026-12-10T10:00:00Z"],
    )

    assert report.id is not None
    assert _differences(session) == []


def test_hard_case_7_failed_payment_listed_in_file_is_flagged_for_review(session):
    report, fake = _run(
        session,
        [_pay("PAY-2026-000005", "200.00", "Failed")],
        ["PAY-2026-000005,200.00,EC-5,2026-12-10T10:00:00Z"],
    )

    assert _differences(session) == [("FAILED_BUT_IN_FILE", "PAY-2026-000005")]
    difference = session.scalars(select(ReconciliationDifference)).one()
    assert difference.reviewed is False
    assert fake.resolved == []  # nothing is changed automatically


def test_hard_case_7_refunded_payment_listed_in_file_is_flagged_too(session):
    """Payments ends a refused payment as Refunded (Failed then Refunded); same review."""
    _run(
        session,
        [_pay("PAY-2026-000008", "90.00", "Refunded")],
        ["PAY-2026-000008,90.00,EC-8,2026-12-10T10:00:00Z"],
    )

    assert _differences(session) == [("FAILED_BUT_IN_FILE", "PAY-2026-000008")]


def test_completed_payment_missing_from_file_is_flagged(session):
    _run(session, [_pay("PAY-2026-000002", "10.00", "Completed")], [])

    assert _differences(session) == [("COMPLETED_BUT_MISSING", "PAY-2026-000002")]


def test_unknown_reference_in_file_is_flagged_not_found(session):
    _run(session, [], ["PAY-2026-999999,99.00,EC-X,2026-12-10T23:59:00Z"])

    assert _differences(session) == [("NOT_FOUND_IN_PAYLINK", "PAY-2026-999999")]


def test_amount_mismatch_is_flagged(session):
    _run(
        session,
        [_pay("PAY-2026-000004", "125.50", "Completed")],
        ["PAY-2026-000004,120.00,EC-4,2026-12-10T11:00:00Z"],
    )

    assert _differences(session) == [("AMOUNT_MISMATCH", "PAY-2026-000004")]


def test_unknown_payment_confirmed_by_file_becomes_completed(session):
    _, fake = _run(
        session,
        [_pay("PAY-2026-000006", "50.00", "Unknown")],
        ["PAY-2026-000006,50.00,EC-6,2026-12-10T12:00:00Z"],
    )

    assert fake.resolved == [("PAY-2026-000006", True)]
    assert _differences(session) == []


def test_unknown_payment_absent_from_file_becomes_failed(session):
    _, fake = _run(session, [_pay("PAY-2026-000007", "50.00", "Unknown")], [])

    assert fake.resolved == [("PAY-2026-000007", False)]
    assert _differences(session) == []


def test_same_file_twice_returns_same_report_without_duplicates(session):
    payments = [_pay("PAY-2026-000005", "200.00", "Failed")]
    rows = ["PAY-2026-000005,200.00,EC-5,2026-12-10T10:00:00Z"]
    first, _ = _run(session, payments, rows)
    second, _ = _run(session, payments, rows)

    assert first.id == second.id
    assert len(_differences(session)) == 1


def test_parser_reads_rows_with_decimal_amounts():
    rows = parse_settlement_csv(HEADER + "PAY-2026-000001,350.00,EC-1,2026-12-10T10:00:00Z\n")

    assert rows[0].payment_reference == "PAY-2026-000001"
    assert rows[0].amount == Decimal("350.00")


@pytest.mark.parametrize(
    "text",
    [
        "payment_reference,amount\nPAY-1,abc\n",  # not a number
        "reference,amount\nPAY-1,1.00\n",  # wrong header
        HEADER + "PAY-1,1.00,x,y\nPAY-1,2.00,x,y\n",  # duplicate reference
        HEADER + "PAY-1,-5.00,x,y\n",  # negative amount
    ],
)
def test_parser_rejects_malformed_files(text):
    with pytest.raises(ValidationError):
        parse_settlement_csv(text)
