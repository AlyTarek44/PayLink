"""Default catalog: the four billers of the brief (docs/contracts/billers.md section 1).

Idempotent: a biller that already exists (even if an admin disabled it) is left alone, so a
container restart never re-enables or duplicates anything.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.catalog.models import Biller
from app.modules.catalog.service import CatalogService

DEFAULT_BILLERS: list[dict] = [
    {
        "code": "ELECTROCO",
        "name": "ElectroCo",
        "services": [
            {
                "name": "Electricity bill",
                "category": "ELECTRICITY",
                "min_amount": "1.00",
                "max_amount": "100000.00",
                "input_fields": [{"name": "meter_number", "field_type": "METER_NUMBER"}],
            }
        ],
    },
    {
        "code": "AQUACO",
        "name": "AquaCo",
        "services": [
            {
                "name": "Water bill",
                "category": "WATER",
                "min_amount": "1.00",
                "max_amount": "100000.00",
                "input_fields": [{"name": "customer_number", "field_type": "CUSTOMER_NUMBER"}],
            }
        ],
    },
    {
        "code": "TOPUPNET",
        "name": "TopUpNet",
        "services": [
            {
                "name": "Mobile top-up",
                "category": "MOBILE_TOP_UP",
                "min_amount": "5.00",
                "max_amount": "10000.00",
                "input_fields": [{"name": "phone_number", "field_type": "PHONE_NUMBER"}],
            }
        ],
    },
    {
        "code": "NETCO",
        "name": "NetCo",
        "services": [
            {
                "name": "Internet bill",
                "category": "INTERNET",
                "min_amount": "1.00",
                "max_amount": "100000.00",
                "input_fields": [{"name": "customer_number", "field_type": "CUSTOMER_NUMBER"}],
            }
        ],
    },
]


def seed_catalog(session: Session) -> None:
    catalog = CatalogService(session)
    for spec in DEFAULT_BILLERS:
        if session.scalar(select(Biller.id).where(Biller.code == spec["code"])) is None:
            catalog.add_biller(code=spec["code"], name=spec["name"], services=spec["services"])
