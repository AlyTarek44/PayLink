"""Catalog tests (FR-6, FR-7): written first, before the implementation (TDD red step)."""

from decimal import Decimal

import pytest

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.errors import ConflictError, NotFoundError, ValidationError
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


@pytest.fixture()
def catalog(session):
    return CatalogService(session)


def _add_electroco(catalog: CatalogService):
    return catalog.add_biller(
        code="ELECTROCO",
        name="ElectroCo",
        services=[
            {
                "name": "Electricity bill",
                "category": "ELECTRICITY",
                "min_amount": "10.00",
                "max_amount": "5000.00",
                "input_fields": [{"name": "meter_number", "field_type": "METER_NUMBER"}],
            }
        ],
    )


def test_added_biller_and_service_appear_in_catalog(catalog):
    _add_electroco(catalog)

    billers = catalog.list_active_billers()

    assert [b.code for b in billers] == ["ELECTROCO"]
    assert [s.name for s in billers[0].services] == ["Electricity bill"]
    assert billers[0].services[0].input_fields[0].name == "meter_number"
    assert billers[0].services[0].input_fields[0].required is True


def test_get_service_by_code_returns_what_payments_needs(catalog):
    _add_electroco(catalog)

    service = catalog.get_service("ELECTROCO")

    assert service.service_code == "ELECTROCO"
    assert service.service_id > 0
    assert service.category == "ELECTRICITY"
    assert service.min_amount == Decimal("10.00")
    assert service.max_amount == Decimal("5000.00")


def test_get_service_is_case_insensitive_and_unknown_code_raises(catalog):
    _add_electroco(catalog)

    assert catalog.get_service("electroco").service_code == "ELECTROCO"
    with pytest.raises(NotFoundError):
        catalog.get_service("NOPE")


def test_disabled_biller_disappears_from_list_and_cannot_be_paid(catalog):
    biller = _add_electroco(catalog)

    catalog.disable_biller(biller.id)

    assert catalog.list_active_billers() == []
    with pytest.raises(NotFoundError):
        catalog.get_service("ELECTROCO")


def test_disabled_service_is_hidden_but_other_services_stay(catalog):
    biller = catalog.add_biller(
        code="AQUACO",
        name="AquaCo",
        services=[
            {"name": "Water", "category": "WATER", "min_amount": "5", "max_amount": "900"},
            {"name": "Sewage", "category": "WATER", "min_amount": "5", "max_amount": "900"},
        ],
    )
    sewage = next(s for s in biller.services if s.name == "Sewage")

    catalog.disable_service(sewage.id)

    visible = catalog.list_active_billers()[0].services
    assert [s.name for s in visible] == ["Water"]


def test_edit_biller_and_service_are_saved(catalog):
    biller = _add_electroco(catalog)
    service_id = biller.services[0].id

    catalog.update_biller(biller.id, name="ElectroCo Egypt")
    catalog.update_service(service_id, max_amount="8000.00")

    assert catalog.list_active_billers()[0].name == "ElectroCo Egypt"
    assert catalog.get_service("ELECTROCO").max_amount == Decimal("8000.00")


def test_duplicate_biller_code_is_rejected(catalog):
    _add_electroco(catalog)

    with pytest.raises(ConflictError):
        _add_electroco(catalog)


def test_amount_limits_must_be_valid_decimals(catalog):
    with pytest.raises(ValidationError):
        catalog.add_biller(
            code="BAD",
            name="Bad",
            services=[{"name": "S", "category": "WATER", "min_amount": "50", "max_amount": "10"}],
        )
    with pytest.raises(ValidationError):
        catalog.add_biller(
            code="BAD2",
            name="Bad2",
            services=[{"name": "S", "category": "WATER", "min_amount": 1.5, "max_amount": "10"}],
        )


def test_fee_service_can_resolve_descriptor_by_service_id(catalog):
    biller = _add_electroco(catalog)
    service_id = biller.services[0].id

    descriptor = catalog.get_descriptor(service_id)

    assert descriptor.biller_id == biller.id
    assert descriptor.category == "ELECTRICITY"
    assert descriptor.service_id == service_id
