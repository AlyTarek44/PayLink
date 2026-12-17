"""Catalog REST endpoints: admin management (FR-6) and customer browsing (FR-7)."""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.audit.service import AuditService
from app.modules.catalog.models import Biller
from app.modules.catalog.service import CatalogService

DbSession = Annotated[Session, Depends(get_db)]

admin_router = APIRouter(prefix="/api/v1/admin", tags=["Catalog (admin)"])
public_router = APIRouter(prefix="/api/v1", tags=["Catalog"])


class InputFieldIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    field_type: str = Field(min_length=1, max_length=30)
    required: bool = True


class ServiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    category: str = Field(min_length=1, max_length=30)
    min_amount: Decimal
    max_amount: Decimal
    input_fields: list[InputFieldIn] = []


class AddBillerRequest(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=255)
    services: list[ServiceIn] = Field(min_length=1)
    who: str = Field(default="admin", min_length=1, max_length=255)
    reason: str = Field(default="Admin added biller", max_length=255)


class UpdateBillerRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    who: str = Field(default="admin", min_length=1, max_length=255)


class UpdateServiceRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    who: str = Field(default="admin", min_length=1, max_length=255)


class WhoRequest(BaseModel):
    who: str = Field(default="admin", min_length=1, max_length=255)


def _admin_biller(biller: Biller) -> dict[str, object]:
    return {
        "id": biller.id,
        "code": biller.code,
        "name": biller.name,
        "status": biller.status,
        "services": [
            {"id": s.id, "name": s.name, "category": s.category, "status": s.status}
            for s in biller.services
        ],
    }


def _audit(db: Session, who: str, action: str, target: str, why: str) -> None:
    AuditService(db).record(who=who, why=why, action=action, target_reference=target)


@admin_router.post("/billers", status_code=status.HTTP_201_CREATED)
def add_biller(payload: AddBillerRequest, db: DbSession):
    biller = CatalogService(db).add_biller(
        code=payload.code,
        name=payload.name,
        services=[s.model_dump() for s in payload.services],
    )
    _audit(db, payload.who, "ADMIN_ADD_BILLER", f"BILLER-{biller.code}", payload.reason)
    db.commit()
    return _admin_biller(biller)


@admin_router.patch("/billers/{biller_id}")
def update_biller(biller_id: int, payload: UpdateBillerRequest, db: DbSession):
    biller = CatalogService(db).update_biller(biller_id, name=payload.name)
    _audit(db, payload.who, "ADMIN_EDIT_BILLER", f"BILLER-{biller.code}", "Admin edited biller")
    db.commit()
    return _admin_biller(biller)


@admin_router.post("/billers/{biller_id}/disable")
def disable_biller(biller_id: int, db: DbSession, payload: WhoRequest | None = None):
    biller = CatalogService(db).disable_biller(biller_id)
    who = payload.who if payload else "admin"
    _audit(db, who, "ADMIN_DISABLE_BILLER", f"BILLER-{biller.code}", "Admin disabled biller")
    db.commit()
    return _admin_biller(biller)


@admin_router.patch("/services/{service_id}")
def update_service(service_id: int, payload: UpdateServiceRequest, db: DbSession):
    service = CatalogService(db).update_service(
        service_id,
        name=payload.name,
        min_amount=payload.min_amount,
        max_amount=payload.max_amount,
    )
    _audit(db, payload.who, "ADMIN_EDIT_SERVICE", f"SERVICE-{service.id}", "Admin edited service")
    db.commit()
    return {"id": service.id, "name": service.name, "status": service.status}


@admin_router.post("/services/{service_id}/disable")
def disable_service(service_id: int, db: DbSession, payload: WhoRequest | None = None):
    service = CatalogService(db).disable_service(service_id)
    who = payload.who if payload else "admin"
    _audit(db, who, "ADMIN_DISABLE_SERVICE", f"SERVICE-{service.id}", "Admin disabled service")
    db.commit()
    return {"id": service.id, "name": service.name, "status": service.status}


@public_router.get("/billers")
def list_billers(db: DbSession):
    """Active billers with their active services and required input fields (FR-7)."""
    return {
        "items": [
            {
                "id": b.id,
                "code": b.code,
                "name": b.name,
                "services": [
                    {
                        "id": s.id,
                        "name": s.name,
                        "category": s.category,
                        "min_amount": f"{s.min_amount:.2f}",
                        "max_amount": f"{s.max_amount:.2f}",
                        "input_fields": [
                            {"name": f.name, "field_type": f.field_type, "required": f.required}
                            for f in s.input_fields
                        ],
                    }
                    for s in b.services
                ],
            }
            for b in CatalogService(db).list_active_billers()
        ]
    }
