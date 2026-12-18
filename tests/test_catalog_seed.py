"""The catalog must not be empty after start-up: the four billers of the brief are seeded."""

from decimal import Decimal

import pytest

from app.core.database import Base, create_db_engine, create_session_factory
from app.modules.catalog.seed import seed_catalog
from app.modules.catalog.service import CatalogService


@pytest.fixture()
def session():
    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = create_session_factory(engine)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_seed_adds_the_four_billers_with_their_input_fields(session):
    seed_catalog(session)
    session.commit()

    billers = {b.code: b for b in CatalogService(session).list_active_billers()}

    assert set(billers) == {"ELECTROCO", "AQUACO", "TOPUPNET", "NETCO"}
    fields = {code: billers[code].services[0].input_fields[0] for code in billers}
    assert (fields["ELECTROCO"].name, fields["ELECTROCO"].field_type) == (
        "meter_number",
        "METER_NUMBER",
    )
    assert fields["AQUACO"].name == "customer_number"
    assert fields["TOPUPNET"].name == "phone_number"
    assert fields["NETCO"].name == "customer_number"


def test_seed_uses_the_fee_categories_and_topupnet_limits(session):
    seed_catalog(session)
    catalog = CatalogService(session)

    assert catalog.get_service("ELECTROCO").category == "ELECTRICITY"
    assert catalog.get_service("AQUACO").category == "WATER"
    assert catalog.get_service("NETCO").category == "INTERNET"
    topup = catalog.get_service("TOPUPNET")
    assert topup.category == "MOBILE_TOP_UP"
    assert (topup.min_amount, topup.max_amount) == (Decimal("5.00"), Decimal("10000.00"))


def test_seed_is_idempotent_and_keeps_admin_changes(session):
    seed_catalog(session)
    catalog = CatalogService(session)
    catalog.disable_biller(catalog.list_active_billers()[0].id)
    session.commit()

    seed_catalog(session)  # a restart must not re-enable or duplicate anything
    session.commit()

    assert len(catalog.list_active_billers()) == 3
