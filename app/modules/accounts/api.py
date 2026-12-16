"""FastAPI REST endpoints for Accounts, Wallets, Top-ups, Blocking, and Limits."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.money import format_egp
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod
from app.modules.accounts.wallet_service import WalletService

DbSession = Annotated[Session, Depends(get_db)]

router = APIRouter(prefix="/api/v1", tags=["Accounts and Wallet"])


class RegisterCustomerRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    phone: str = Field(..., min_length=5, max_length=20)


class RegisterAgentRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    phone: str = Field(..., min_length=5, max_length=20)
    shop_name: str = Field(..., min_length=1, max_length=255)


class UpgradeAccountRequest(BaseModel):
    who: str = Field(default="admin", min_length=1, max_length=255)
    staff_user_id: int | None = None
    reason: str = Field(default="Admin upgraded customer to VERIFIED", max_length=255)


class TopUpRequest(BaseModel):
    amount: Decimal
    method: TopUpMethod
    agent_id: int | None = None


class BlockAccountRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=255)
    blocked_until: datetime | None = None
    who: str = Field(default="support", min_length=1, max_length=255)
    staff_user_id: int | None = None


class UnblockAccountRequest(BaseModel):
    reason: str = Field(default="Support unblocked account", max_length=255)
    who: str = Field(default="support", min_length=1, max_length=255)
    staff_user_id: int | None = None


class UpdateLimitPolicyRequest(BaseModel):
    daily_limit: Decimal
    min_payment: Decimal
    max_payment: Decimal
    who: str = Field(default="admin", min_length=1, max_length=255)
    staff_user_id: int | None = None
    reason: str = Field(default="Admin updated limit policy", max_length=255)


def _serialize_account(account) -> dict[str, object]:
    return {
        "id": account.id,
        "account_type": account.account_type,
        "name": account.name,
        "phone": account.phone,
        "status": account.status,
        "verification_level": account.verification_level,
        "shop_name": account.shop_name,
        "blocked_until": account.blocked_until.isoformat() if account.blocked_until else None,
    }


@router.post("/customers", status_code=status.HTTP_201_CREATED)
def register_customer(payload: RegisterCustomerRequest, db: DbSession):
    """Register a new customer with BASIC verification level and a wallet (FR-1)."""
    service = AccountsService(db)
    account = service.register_customer(name=payload.name, phone=payload.phone)
    db.commit()
    return _serialize_account(account)


@router.post("/agents", status_code=status.HTTP_201_CREATED)
def register_agent(payload: RegisterAgentRequest, db: DbSession):
    """Register a new agent with a wallet (FR-4, FR-17)."""
    service = AccountsService(db)
    account = service.register_agent(
        name=payload.name,
        phone=payload.phone,
        shop_name=payload.shop_name,
    )
    db.commit()
    return _serialize_account(account)


@router.post("/customers/{account_id}/upgrade")
def upgrade_customer(
    account_id: int,
    payload: UpgradeAccountRequest,
    db: DbSession,
):
    """Upgrade a customer account to VERIFIED (FR-2)."""
    service = AccountsService(db)
    account = service.upgrade_to_verified(
        account_id=account_id,
        staff_user_id=payload.staff_user_id,
        who=payload.who,
        reason=payload.reason,
    )
    db.commit()
    return _serialize_account(account)


@router.get("/wallets/{account_id}/balance")
def get_wallet_balance(account_id: int, db: DbSession):
    """Return available and held wallet balances computed from the ledger (FR-3, FR-5)."""
    service = WalletService(db)
    bal = service.get_balance(account_id)
    return {
        "wallet_id": bal.wallet_id,
        "account_id": bal.account_id,
        "available": format_egp(bal.available),
        "held": format_egp(bal.held),
        "currency": "EGP",
    }


@router.get("/wallets/{account_id}/history")
def get_wallet_history(
    account_id: int,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    """Return ledger transaction history for an account, newest first (FR-3)."""
    service = WalletService(db)
    entries = service.get_history(account_id, limit=limit)
    return {
        "account_id": account_id,
        "items": [
            {
                "id": e.id,
                "entry_type": e.entry_type,
                "balance_type": e.balance_type,
                "amount": format_egp(e.amount),
                "reference": e.reference,
                "audit_record_id": e.audit_record_id,
                "created_at": e.created_at.isoformat(),
            }
            for e in entries
        ],
    }


@router.post("/wallets/{account_id}/top-ups", status_code=status.HTTP_201_CREATED)
def top_up_wallet(
    account_id: int,
    payload: TopUpRequest,
    db: DbSession,
):
    """Top up a wallet via SIMULATED_CARD or AGENT_CASH (FR-4)."""
    service = WalletService(db)
    top_up = service.top_up(
        account_id=account_id,
        amount=payload.amount,
        method=payload.method,
        agent_id=payload.agent_id,
    )
    bal = service.get_balance(account_id)
    db.commit()
    return {
        "top_up_id": top_up.id,
        "account_id": account_id,
        "amount": format_egp(top_up.amount),
        "method": top_up.method,
        "agent_id": top_up.agent_id,
        "available_balance": format_egp(bal.available),
        "held_balance": format_egp(bal.held),
        "currency": "EGP",
    }


@router.post("/accounts/{account_id}/block")
def block_account(
    account_id: int,
    payload: BlockAccountRequest,
    db: DbSession,
):
    """Block an account (FR-21)."""
    service = AccountsService(db)
    service.block_account(
        account_id=account_id,
        reason=payload.reason,
        blocked_until=payload.blocked_until,
        staff_user_id=payload.staff_user_id,
        who=payload.who,
    )
    account = service.get_account(account_id)
    db.commit()
    return _serialize_account(account)


@router.post("/accounts/{account_id}/unblock")
def unblock_account(
    account_id: int,
    payload: UnblockAccountRequest,
    db: DbSession,
):
    """Unblock a blocked account (FR-21)."""
    service = AccountsService(db)
    account = service.unblock_account(
        account_id=account_id,
        reason=payload.reason,
        staff_user_id=payload.staff_user_id,
        who=payload.who,
    )
    db.commit()
    return _serialize_account(account)


@router.get("/admin/limits")
def list_limit_policies(db: DbSession):
    """List configured single-payment and daily limit policies (FR-18, FR-24)."""
    service = AccountsService(db)
    return {
        "items": [
            {
                "verification_level": p.verification_level,
                "daily_limit": format_egp(p.daily_limit),
                "min_payment": format_egp(p.min_payment),
                "max_payment": format_egp(p.max_payment),
            }
            for p in service.list_limit_policies()
        ]
    }


@router.put("/admin/limits/{verification_level}")
def update_limit_policy(
    verification_level: str,
    payload: UpdateLimitPolicyRequest,
    db: DbSession,
):
    """Edit limit values without redeploying and log an audit record (FR-24, FR-25)."""
    service = AccountsService(db)
    policy = service.update_limit_policy(
        verification_level=verification_level,
        daily_limit=payload.daily_limit,
        min_payment=payload.min_payment,
        max_payment=payload.max_payment,
        who=payload.who,
        staff_user_id=payload.staff_user_id,
        reason=payload.reason,
    )
    db.commit()
    return {
        "verification_level": policy.verification_level,
        "daily_limit": format_egp(policy.daily_limit),
        "min_payment": format_egp(policy.min_payment),
        "max_payment": format_egp(policy.max_payment),
    }
