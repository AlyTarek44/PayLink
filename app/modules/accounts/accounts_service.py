"""AccountsService for registration, upgrades, blocking/unblocking, and limits."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import utc_now
from app.core.errors import AccountNotFoundError, ConflictError, NotFoundError, ValidationError
from app.core.money import ensure_positive
from app.modules.accounts.models import (
    Account,
    AccountStatus,
    AccountType,
    LimitPolicy,
    VelocityPolicy,
    VerificationLevel,
    Wallet,
)
from app.modules.audit.service import AuditService


class AccountsService:
    """Manages customer/agent accounts, verification levels, blocking, and limit policies.

    Implements ``app.modules.payments.ports.AccountBlockPort``.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._audit = AuditService(session)

    def register_customer(self, *, name: str, phone: str) -> Account:
        """Register a new customer with BASIC verification level and a wallet (FR-1)."""
        clean_name = name.strip()
        clean_phone = phone.strip()
        if not clean_name or not clean_phone:
            raise ValidationError("Customer name and phone are required")

        existing = self._session.scalar(select(Account).where(Account.phone == clean_phone))
        if existing is not None:
            raise ConflictError(f"Phone {clean_phone} is already registered")

        account = Account(
            account_type=AccountType.CUSTOMER.value,
            name=clean_name,
            phone=clean_phone,
            status=AccountStatus.ACTIVE.value,
            verification_level=VerificationLevel.BASIC.value,
        )
        self._session.add(account)
        self._session.flush()

        wallet = Wallet(account_id=account.id)
        self._session.add(wallet)
        self._session.flush()

        self._audit.record(
            who=f"customer:{account.id}",
            why="New customer registration with BASIC verification level",
            action="ACCOUNT_REGISTER_CUSTOMER",
            target_reference=f"ACCOUNT-{account.id}",
        )
        return account

    def register_agent(self, *, name: str, phone: str, shop_name: str) -> Account:
        """Register a new agent with a wallet for terminal payments and commissions."""
        clean_name = name.strip()
        clean_phone = phone.strip()
        clean_shop = shop_name.strip()
        if not clean_name or not clean_phone or not clean_shop:
            raise ValidationError("Agent name, phone, and shop_name are required")

        existing = self._session.scalar(select(Account).where(Account.phone == clean_phone))
        if existing is not None:
            raise ConflictError(f"Phone {clean_phone} is already registered")

        account = Account(
            account_type=AccountType.AGENT.value,
            name=clean_name,
            phone=clean_phone,
            status=AccountStatus.ACTIVE.value,
            shop_name=clean_shop,
        )
        self._session.add(account)
        self._session.flush()

        wallet = Wallet(account_id=account.id)
        self._session.add(wallet)
        self._session.flush()

        self._audit.record(
            who=f"agent:{account.id}",
            why=f"New agent registration for shop {clean_shop}",
            action="ACCOUNT_REGISTER_AGENT",
            target_reference=f"ACCOUNT-{account.id}",
        )
        return account

    def get_account(self, account_id: int) -> Account:
        """Fetch an account by ID or raise AccountNotFoundError."""
        account = self._session.get(Account, account_id)
        if account is None:
            raise AccountNotFoundError(f"Account {account_id} not found")
        return account

    def upgrade_to_verified(
        self,
        *,
        account_id: int,
        staff_user_id: int | None = None,
        who: str = "admin",
        reason: str = "Admin upgraded customer to VERIFIED",
    ) -> Account:
        """Upgrade a BASIC customer account to VERIFIED (FR-2, audited FR-25)."""
        account = self.get_account(account_id)
        if account.account_type != AccountType.CUSTOMER.value:
            raise ValidationError("Only CUSTOMER accounts can be upgraded to VERIFIED")

        account.verification_level = VerificationLevel.VERIFIED.value
        self._session.flush()

        self._audit.record(
            who=who,
            why=reason,
            action="ACCOUNT_UPGRADE_VERIFIED",
            target_reference=f"ACCOUNT-{account.id}",
            staff_user_id=staff_user_id,
        )
        return account

    # --- AccountBlockPort implementation (app/modules/payments/ports.py) ---

    def block_account(
        self,
        account_id: int,
        reason: str,
        blocked_until: datetime | None = None,
        *,
        staff_user_id: int | None = None,
        who: str = "system:fraud",
    ) -> None:
        """Block an account indefinitely or until blocked_until (FR-19, FR-21)."""
        account = self.get_account(account_id)
        account.status = AccountStatus.BLOCKED.value
        account.blocked_until = blocked_until
        self._session.flush()

        self._audit.record(
            who=who,
            why=reason.strip() or "Account blocked",
            action="ACCOUNT_BLOCK",
            target_reference=f"ACCOUNT-{account.id}",
            staff_user_id=staff_user_id,
        )

    def unblock_account(
        self,
        *,
        account_id: int,
        reason: str = "Support unblocked account",
        staff_user_id: int | None = None,
        who: str = "support",
    ) -> Account:
        """Unblock a blocked account so it can pay again (FR-21)."""
        account = self.get_account(account_id)
        account.status = AccountStatus.ACTIVE.value
        account.blocked_until = None
        self._session.flush()

        self._audit.record(
            who=who,
            why=reason.strip() or "Account unblocked",
            action="ACCOUNT_UNBLOCK",
            target_reference=f"ACCOUNT-{account.id}",
            staff_user_id=staff_user_id,
        )
        return account

    def is_blocked(self, account_id: int, now: datetime | None = None) -> bool:
        """Return True if the account is currently blocked."""
        account = self.get_account(account_id)
        if account.status != AccountStatus.BLOCKED.value:
            return False
        if account.blocked_until is None:
            return True
        current = now or utc_now()
        blocked_until = account.blocked_until
        if blocked_until.tzinfo is None and current.tzinfo is not None:
            blocked_until = blocked_until.replace(tzinfo=timezone.utc)
        return blocked_until > current

    # --- Configurable limits & velocity policies (FR-18, FR-19, FR-24) ---

    def list_limit_policies(self) -> list[LimitPolicy]:
        """Return all verification-level limit policies."""
        return list(
            self._session.scalars(select(LimitPolicy).order_by(LimitPolicy.verification_level))
        )

    def get_limit_policy(self, verification_level: str) -> LimitPolicy:
        """Fetch the configured LimitPolicy for BASIC or VERIFIED."""
        level = verification_level.upper()
        policy = self._session.scalar(
            select(LimitPolicy).where(LimitPolicy.verification_level == level)
        )
        if policy is None:
            raise NotFoundError(f"LimitPolicy for level {level!r} not found")
        return policy

    def update_limit_policy(
        self,
        *,
        verification_level: str,
        daily_limit: Decimal,
        min_payment: Decimal,
        max_payment: Decimal,
        who: str = "admin",
        staff_user_id: int | None = None,
        reason: str = "Admin updated limit policy",
    ) -> LimitPolicy:
        """Update limit values without redeploying and record an audit entry (FR-24, FR-25)."""
        daily = ensure_positive(daily_limit, "daily_limit")
        min_amt = ensure_positive(min_payment, "min_payment")
        max_amt = ensure_positive(max_payment, "max_payment")
        if min_amt > max_amt:
            raise ValidationError("min_payment cannot exceed max_payment")

        level = verification_level.upper()
        policy = self._session.scalar(
            select(LimitPolicy).where(LimitPolicy.verification_level == level)
        )
        if policy is None:
            policy = LimitPolicy(
                verification_level=level,
                daily_limit=daily,
                min_payment=min_amt,
                max_payment=max_amt,
            )
            self._session.add(policy)
        else:
            policy.daily_limit = daily
            policy.min_payment = min_amt
            policy.max_payment = max_amt
        self._session.flush()

        self._audit.record(
            who=who,
            why=reason,
            action="ADMIN_UPDATE_LIMIT_POLICY",
            target_reference=f"LIMIT_POLICY-{level}",
            staff_user_id=staff_user_id,
        )
        return policy

    def get_velocity_policy(self) -> VelocityPolicy:
        """Return the configured velocity policy."""
        policy = self._session.scalar(select(VelocityPolicy).order_by(VelocityPolicy.id.desc()))
        if policy is None:
            raise NotFoundError("VelocityPolicy is not seeded")
        return policy
