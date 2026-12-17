"""FastAPI REST endpoints for admin fee rule and promotion management (FR-16, FR-24)."""

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.money import format_egp
from app.modules.audit.service import AuditService
from app.modules.fees.service import FeeService

DbSession = Annotated[Session, Depends(get_db)]

router = APIRouter(prefix="/api/v1/admin", tags=["Fees and Commissions"])


class FeeTierInput(BaseModel):
    up_to_amount: Decimal | None = None
    fee: Decimal


class UpsertFeeRuleRequest(BaseModel):
    rule_type: str = Field(..., min_length=1, max_length=30)
    fixed_fee: Decimal | None = None
    rate: Decimal | None = None
    minimum_fee: Decimal | None = None
    tiers: list[FeeTierInput] | None = None
    who: str = Field(default="admin", min_length=1, max_length=255)
    staff_user_id: int | None = None
    reason: str = Field(default="Admin updated fee rule", max_length=255)


class CreatePromotionRequest(BaseModel):
    biller_id: int
    start_date: date
    end_date: date
    who: str = Field(default="admin", min_length=1, max_length=255)
    staff_user_id: int | None = None
    reason: str = Field(default="Admin created zero-fee promotion", max_length=255)


def _serialize_fee_rule(rule) -> dict[str, object]:
    return {
        "id": rule.id,
        "category": rule.category,
        "rule_type": rule.rule_type,
        "fixed_fee": format_egp(rule.fixed_fee) if rule.fixed_fee is not None else None,
        "rate": f"{rule.rate:.4f}" if rule.rate is not None else None,
        "minimum_fee": format_egp(rule.minimum_fee) if rule.minimum_fee is not None else None,
        "tiers": [
            {
                "up_to_amount": (
                    format_egp(t.up_to_amount) if t.up_to_amount is not None else None
                ),
                "fee": format_egp(t.fee),
            }
            for t in rule.tiers
        ],
    }


@router.get("/fees")
def list_fee_rules(db: DbSession):
    """List all configured fee rules (FR-16, FR-24)."""
    service = FeeService(db)
    return {"items": [_serialize_fee_rule(r) for r in service.list_fee_rules()]}


@router.put("/fees/{category}")
def upsert_fee_rule(
    category: str,
    payload: UpsertFeeRuleRequest,
    db: DbSession,
):
    """Update a fee rule without redeploying and log an audit record (FR-24, FR-25)."""
    service = FeeService(db)
    audit = AuditService(db)
    tiers = [(t.up_to_amount, t.fee) for t in payload.tiers] if payload.tiers else None
    rule = service.upsert_fee_rule(
        category=category,
        rule_type=payload.rule_type,
        fixed_fee=payload.fixed_fee,
        rate=payload.rate,
        minimum_fee=payload.minimum_fee,
        tiers=tiers,
    )
    audit.record(
        who=payload.who,
        why=payload.reason,
        action="ADMIN_UPDATE_FEE_RULE",
        target_reference=f"FEE_RULE-{rule.category}",
        staff_user_id=payload.staff_user_id,
    )
    db.commit()
    return _serialize_fee_rule(rule)


@router.post("/promotions", status_code=status.HTTP_201_CREATED)
def create_promotion(payload: CreatePromotionRequest, db: DbSession):
    """Create a zero-fee promotion period for a biller (FR-16, FR-25)."""
    service = FeeService(db)
    audit = AuditService(db)
    promo = service.create_promotion(
        biller_id=payload.biller_id,
        start_date=payload.start_date,
        end_date=payload.end_date,
    )
    audit.record(
        who=payload.who,
        why=payload.reason,
        action="ADMIN_CREATE_PROMOTION",
        target_reference=f"PROMOTION-{promo.id}",
        staff_user_id=payload.staff_user_id,
    )
    db.commit()
    return {
        "id": promo.id,
        "biller_id": promo.biller_id,
        "start_date": promo.start_date.isoformat(),
        "end_date": promo.end_date.isoformat(),
    }
