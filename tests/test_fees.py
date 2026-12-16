"""TDD tests for Fees and Commissions (FR-16, FR-17, FR-24)."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.errors import FeeRuleNotFoundError
from app.modules.fees.models import CommissionRule, FeeRule, FeeTier, Promotion
from app.modules.fees.service import FeeService, ServiceDescriptor


class _StubServiceLookup:
    """In-memory test resolver mapping service_id -> (biller_id, category)."""

    def __init__(self, mapping: dict[int, ServiceDescriptor]) -> None:
        self._mapping = mapping

    def get_descriptor(self, service_id: int) -> ServiceDescriptor:
        return self._mapping[service_id]


@pytest.fixture()
def db_session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = create_session_factory(engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_fee_tables(session) -> None:
    session.add_all(
        [
            FeeRule(rule_type="FIXED", category="ELECTRICITY", fixed_fee=Decimal("2.50")),
            FeeRule(rule_type="FIXED", category="WATER", fixed_fee=Decimal("2.50")),
            FeeRule(
                rule_type="PERCENTAGE",
                category="MOBILE_TOP_UP",
                rate=Decimal("0.0150"),
                minimum_fee=Decimal("1.00"),
            ),
        ]
    )
    internet_rule = FeeRule(rule_type="TIERED", category="INTERNET")
    session.add(internet_rule)
    session.flush()
    session.add_all(
        [
            FeeTier(
                fee_rule_id=internet_rule.id,
                up_to_amount=Decimal("200.00"),
                fee=Decimal("2.00"),
            ),
            FeeTier(fee_rule_id=internet_rule.id, up_to_amount=None, fee=Decimal("4.00")),
        ]
    )
    session.add(CommissionRule(rate=Decimal("0.4000")))
    session.commit()


def test_fixed_fees_for_electricity_and_water(db_session):
    _seed_fee_tables(db_session)
    lookup = _StubServiceLookup(
        {
            1: ServiceDescriptor(service_id=1, biller_id=10, category="ELECTRICITY"),
            2: ServiceDescriptor(service_id=2, biller_id=20, category="WATER"),
        }
    )
    service = FeeService(db_session, service_lookup=lookup)
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    assert service.calculate_fee(1, Decimal("350.00"), now) == Decimal("2.50")
    assert service.calculate_fee(2, Decimal("120.00"), now) == Decimal("2.50")


def test_percentage_fee_for_mobile_topup_with_minimum_and_rounding(db_session):
    _seed_fee_tables(db_session)
    lookup = _StubServiceLookup(
        {3: ServiceDescriptor(service_id=3, biller_id=30, category="MOBILE_TOP_UP")}
    )
    service = FeeService(db_session, service_lookup=lookup)
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    # 1.5% of 50 = 0.75 -> clamped to minimum 1.00 EGP
    assert service.calculate_fee(3, Decimal("50.00"), now) == Decimal("1.00")
    # 1.5% of 100 = 1.50 EGP
    assert service.calculate_fee(3, Decimal("100.00"), now) == Decimal("1.50")
    # 1.5% of 333.33 = 4.99995 -> rounds HALF_UP to 5.00 EGP
    assert service.calculate_fee(3, Decimal("333.33"), now) == Decimal("5.00")


def test_tiered_fee_for_internet_boundaries(db_session):
    _seed_fee_tables(db_session)
    lookup = _StubServiceLookup(
        {4: ServiceDescriptor(service_id=4, biller_id=40, category="INTERNET")}
    )
    service = FeeService(db_session, service_lookup=lookup)
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    assert service.calculate_fee(4, Decimal("150.00"), now) == Decimal("2.00")
    assert service.calculate_fee(4, Decimal("200.00"), now) == Decimal("2.00")
    assert service.calculate_fee(4, Decimal("200.01"), now) == Decimal("4.00")
    assert service.calculate_fee(4, Decimal("250.00"), now) == Decimal("4.00")


def test_promotion_period_sets_fee_to_zero_inclusively(db_session):
    _seed_fee_tables(db_session)
    db_session.add(
        Promotion(biller_id=10, start_date=date(2026, 12, 1), end_date=date(2026, 12, 31))
    )
    db_session.commit()

    lookup = _StubServiceLookup(
        {
            1: ServiceDescriptor(service_id=1, biller_id=10, category="ELECTRICITY"),
            2: ServiceDescriptor(service_id=2, biller_id=20, category="WATER"),
        }
    )
    service = FeeService(db_session, service_lookup=lookup)

    assert service.calculate_fee(
        1, Decimal("350.00"), datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    ) == Decimal("0.00")
    assert service.calculate_fee(
        1, Decimal("350.00"), datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
    ) == Decimal("0.00")
    assert service.calculate_fee(
        1, Decimal("350.00"), datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc)
    ) == Decimal("2.50")
    assert service.calculate_fee(
        2, Decimal("350.00"), datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    ) == Decimal("2.50")


def test_agent_commission_is_40_percent_of_fee(db_session):
    _seed_fee_tables(db_session)
    service = FeeService(db_session)

    assert service.calculate_commission(Decimal("2.50")) == Decimal("1.00")
    assert service.calculate_commission(Decimal("1.50")) == Decimal("0.60")
    assert service.calculate_commission(Decimal("0.00")) == Decimal("0.00")


def test_fee_service_rejects_float_and_reads_updated_db_config(db_session):
    _seed_fee_tables(db_session)
    lookup = _StubServiceLookup(
        {1: ServiceDescriptor(service_id=1, biller_id=10, category="ELECTRICITY")}
    )
    service = FeeService(db_session, service_lookup=lookup)
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    with pytest.raises(TypeError):
        service.calculate_fee(1, 350.0, now)  # type: ignore[arg-type]

    rule = db_session.query(FeeRule).filter_by(category="ELECTRICITY").one()
    rule.fixed_fee = Decimal("3.75")
    db_session.commit()
    assert service.calculate_fee(1, Decimal("350.00"), now) == Decimal("3.75")


def test_fee_service_raises_when_rule_missing(db_session):
    lookup = _StubServiceLookup(
        {99: ServiceDescriptor(service_id=99, biller_id=99, category="UNKNOWN_CAT")}
    )
    service = FeeService(db_session, service_lookup=lookup)
    with pytest.raises(FeeRuleNotFoundError):
        service.calculate_fee(
            99, Decimal("100.00"), datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        )


def test_fee_strategies_directly():
    from app.modules.fees.strategies import (
        FeeStrategy,
        FixedFeeStrategy,
        PercentageFeeStrategy,
        TieredFeeStrategy,
        TierSpec,
    )

    fixed: FeeStrategy = FixedFeeStrategy(Decimal("2.50"))
    pct: FeeStrategy = PercentageFeeStrategy(rate=Decimal("0.0150"), minimum_fee=Decimal("1.00"))
    tiered: FeeStrategy = TieredFeeStrategy(
        [
            TierSpec(up_to_amount=Decimal("200.00"), fee=Decimal("2.00")),
            TierSpec(up_to_amount=None, fee=Decimal("4.00")),
        ]
    )

    assert fixed.calculate(Decimal("500.00")) == Decimal("2.50")
    assert pct.calculate(Decimal("50.00")) == Decimal("1.00")
    assert pct.calculate(Decimal("200.00")) == Decimal("3.00")
    assert tiered.calculate(Decimal("200.00")) == Decimal("2.00")
    assert tiered.calculate(Decimal("200.01")) == Decimal("4.00")
