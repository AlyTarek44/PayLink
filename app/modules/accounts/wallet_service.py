"""WalletService implementing ledger-based balances, holds, top-ups, and WalletPort."""

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import (
    AccountNotFoundError,
    HoldNotFoundError,
    InsufficientFundsError,
    ValidationError,
    WalletNotFoundError,
)
from app.core.money import ensure_non_negative, ensure_positive, quantize_egp, to_decimal
from app.modules.accounts.models import (
    Account,
    AccountType,
    BalanceType,
    HoldStatus,
    LedgerEntry,
    LedgerEntryType,
    TopUp,
    TopUpMethod,
    Wallet,
)
from app.modules.accounts.models import (
    Hold as HoldModel,
)
from app.modules.audit.service import AuditService
from app.modules.payments.types import Hold as HoldDTO


@dataclass(frozen=True, slots=True)
class WalletBalance:
    """Computed wallet balances derived strictly from ledger_entry sums."""

    wallet_id: int
    account_id: int
    available: Decimal
    held: Decimal


class WalletService:
    """Manages ledger entries, holds, top-ups, fee income, and agent commissions.

    Implements ``app.modules.payments.ports.WalletPort``.
    All methods flush into the caller's session and never commit on their own.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._audit = AuditService(session)

    def get_wallet_for_account(self, account_id: int, *, for_update: bool = False) -> Wallet:
        """Return the wallet owned by account_id, optionally locking the row."""
        stmt = select(Wallet).where(Wallet.account_id == account_id)
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        wallet = self._session.scalar(stmt)
        if wallet is None:
            raise WalletNotFoundError(f"Wallet not found for account {account_id}")
        return wallet

    def get_paylink_wallet(self, *, for_update: bool = False) -> Wallet:
        """Return PayLink's system wallet (creates one if PayLinkAccount exists)."""
        stmt = (
            select(Wallet)
            .join(Account, Wallet.account_id == Account.id)
            .where(Account.account_type == AccountType.PAYLINK.value)
        )
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        wallet = self._session.scalar(stmt)
        if wallet is None:
            raise WalletNotFoundError("PayLink system wallet is not seeded")
        return wallet

    def get_balance(self, account_id: int) -> WalletBalance:
        """Compute available and held balances from ledger_entry rows (FR-3, FR-5)."""
        wallet = self.get_wallet_for_account(account_id)
        available = self._sum_balance(wallet.id, BalanceType.AVAILABLE)
        held = self._sum_balance(wallet.id, BalanceType.HELD)
        return WalletBalance(
            wallet_id=wallet.id,
            account_id=account_id,
            available=available,
            held=held,
        )

    def get_history(self, account_id: int, limit: int = 100) -> list[LedgerEntry]:
        """Return ledger entries for an account's wallet, newest first (FR-3)."""
        wallet = self.get_wallet_for_account(account_id)
        stmt = (
            select(LedgerEntry)
            .where(LedgerEntry.wallet_id == wallet.id)
            .order_by(LedgerEntry.id.desc())
            .limit(limit)
        )
        return list(self._session.scalars(stmt))

    def top_up(
        self,
        *,
        account_id: int,
        amount: Decimal,
        method: TopUpMethod | str,
        agent_id: int | None = None,
        who: str | None = None,
    ) -> TopUp:
        """Credit a wallet via SIMULATED_CARD or AGENT_CASH (FR-4)."""
        valid_amount = ensure_positive(amount, field="amount")
        method_enum = TopUpMethod(method)
        if method_enum is TopUpMethod.AGENT_CASH:
            if agent_id is None:
                raise ValidationError("AGENT_CASH top-up requires agent_id")
            agent = self._session.get(Account, agent_id)
            if agent is None or agent.account_type != AccountType.AGENT.value:
                raise AccountNotFoundError(f"Agent {agent_id} not found")
        elif agent_id is not None:
            raise ValidationError("agent_id is only allowed for AGENT_CASH top-ups")

        wallet = self.get_wallet_for_account(account_id, for_update=True)
        top_up = TopUp(
            wallet_id=wallet.id,
            agent_id=agent_id,
            amount=valid_amount,
            method=method_enum.value,
        )
        self._session.add(top_up)
        self._session.flush()

        ref = f"TOPUP-{top_up.id}"
        actor = who or (f"agent:{agent_id}" if agent_id is not None else f"customer:{account_id}")
        self._append_ledger_entry(
            wallet_id=wallet.id,
            amount=valid_amount,
            entry_type=LedgerEntryType.TOP_UP,
            balance_type=BalanceType.AVAILABLE,
            reference=ref,
            who=actor,
            why=f"Wallet top-up via {method_enum.value}",
            action="WALLET_TOP_UP",
        )
        return top_up

    # --- WalletPort implementation (app/modules/payments/ports.py) ---

    def hold_funds(self, customer_id: int, payment_reference: str, amount: Decimal) -> HoldDTO:
        """Reserve funds once for a payment reference (idempotent, concurrency-safe)."""
        valid_amount = ensure_positive(amount, field="amount")
        ref = payment_reference.strip()
        if not ref:
            raise ValidationError("payment_reference cannot be empty")

        wallet = self.get_wallet_for_account(customer_id, for_update=True)

        existing = self._session.scalar(select(HoldModel).where(HoldModel.payment_reference == ref))
        if existing is not None:
            return HoldDTO(
                payment_reference=existing.payment_reference,
                amount=quantize_egp(existing.amount),
            )

        available = self._sum_balance(wallet.id, BalanceType.AVAILABLE)
        if available < valid_amount:
            raise InsufficientFundsError(
                f"Account {customer_id} has available balance {available:.2f} EGP, "
                f"cannot hold {valid_amount:.2f} EGP for {ref}"
            )

        hold = HoldModel(
            wallet_id=wallet.id,
            payment_reference=ref,
            amount=valid_amount,
            status=HoldStatus.ACTIVE.value,
        )
        self._session.add(hold)
        self._session.flush()

        actor = f"customer:{customer_id}"
        why = f"Reserve funds for payment {ref}"
        self._append_ledger_entry(
            wallet_id=wallet.id,
            amount=-valid_amount,
            entry_type=LedgerEntryType.HOLD,
            balance_type=BalanceType.AVAILABLE,
            reference=ref,
            who=actor,
            why=why,
            action="WALLET_HOLD_DEBIT_AVAILABLE",
        )
        self._append_ledger_entry(
            wallet_id=wallet.id,
            amount=valid_amount,
            entry_type=LedgerEntryType.HOLD,
            balance_type=BalanceType.HELD,
            reference=ref,
            who=actor,
            why=why,
            action="WALLET_HOLD_CREDIT_HELD",
        )
        return HoldDTO(payment_reference=ref, amount=valid_amount)

    def capture_hold(self, payment_reference: str) -> None:
        """Convert an ACTIVE hold into a final CHARGE (idempotent)."""
        hold = self._get_hold(payment_reference, for_update=True)
        if hold.status == HoldStatus.CAPTURED.value:
            return
        if hold.status != HoldStatus.ACTIVE.value:
            raise ValidationError(
                f"Cannot capture hold for {payment_reference} in status {hold.status}"
            )

        hold.status = HoldStatus.CAPTURED.value
        self._session.flush()
        self._append_ledger_entry(
            wallet_id=hold.wallet_id,
            amount=-quantize_egp(hold.amount),
            entry_type=LedgerEntryType.CHARGE,
            balance_type=BalanceType.HELD,
            reference=hold.payment_reference,
            who="system:payment-engine",
            why=f"Capture held funds for confirmed payment {hold.payment_reference}",
            action="WALLET_CAPTURE_HOLD",
        )

    def release_hold(self, payment_reference: str, reason: str) -> None:
        """Release an ACTIVE hold back to AVAILABLE balance (idempotent)."""
        hold = self._get_hold(payment_reference, for_update=True)
        if hold.status == HoldStatus.RELEASED.value:
            return
        if hold.status != HoldStatus.ACTIVE.value:
            raise ValidationError(
                f"Cannot release hold for {payment_reference} in status {hold.status}"
            )

        amount = quantize_egp(hold.amount)
        hold.status = HoldStatus.RELEASED.value
        self._session.flush()

        why = f"Release hold for {hold.payment_reference}: {reason.strip() or 'payment failed'}"
        self._append_ledger_entry(
            wallet_id=hold.wallet_id,
            amount=-amount,
            entry_type=LedgerEntryType.RELEASE,
            balance_type=BalanceType.HELD,
            reference=hold.payment_reference,
            who="system:payment-engine",
            why=why,
            action="WALLET_RELEASE_DEBIT_HELD",
        )
        self._append_ledger_entry(
            wallet_id=hold.wallet_id,
            amount=amount,
            entry_type=LedgerEntryType.RELEASE,
            balance_type=BalanceType.AVAILABLE,
            reference=hold.payment_reference,
            who="system:payment-engine",
            why=why,
            action="WALLET_RELEASE_CREDIT_AVAILABLE",
        )

    def credit_fee_income(self, payment_reference: str, amount: Decimal) -> None:
        """Credit PayLink's system wallet with service fee income (idempotent)."""
        valid_amount = ensure_non_negative(amount, field="amount")
        if valid_amount == Decimal("0.00"):
            return
        ref = payment_reference.strip()
        paylink_wallet = self.get_paylink_wallet(for_update=True)

        existing = self._session.scalar(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == paylink_wallet.id,
                LedgerEntry.reference == ref,
                LedgerEntry.entry_type == LedgerEntryType.FEE_INCOME.value,
            )
        )
        if existing is not None:
            return

        self._append_ledger_entry(
            wallet_id=paylink_wallet.id,
            amount=valid_amount,
            entry_type=LedgerEntryType.FEE_INCOME,
            balance_type=BalanceType.AVAILABLE,
            reference=ref,
            who="system:payment-engine",
            why=f"Service fee income for completed payment {ref}",
            action="PAYLINK_CREDIT_FEE_INCOME",
        )

    def transfer_commission(self, payment_reference: str, agent_id: int, amount: Decimal) -> None:
        """Transfer agent commission from PayLink's wallet to the agent (idempotent)."""
        valid_amount = ensure_non_negative(amount, field="amount")
        if valid_amount == Decimal("0.00"):
            return
        ref = payment_reference.strip()

        agent = self._session.get(Account, agent_id)
        if agent is None or agent.account_type != AccountType.AGENT.value:
            raise AccountNotFoundError(f"Agent {agent_id} not found")

        paylink_wallet = self.get_paylink_wallet(for_update=True)
        agent_wallet = self.get_wallet_for_account(agent_id, for_update=True)

        existing = self._session.scalar(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == agent_wallet.id,
                LedgerEntry.reference == ref,
                LedgerEntry.entry_type == LedgerEntryType.COMMISSION.value,
            )
        )
        if existing is not None:
            return

        self._append_ledger_entry(
            wallet_id=paylink_wallet.id,
            amount=-valid_amount,
            entry_type=LedgerEntryType.COMMISSION,
            balance_type=BalanceType.AVAILABLE,
            reference=ref,
            who="system:payment-engine",
            why=f"Agent commission payout to agent:{agent_id} for payment {ref}",
            action="PAYLINK_DEBIT_COMMISSION",
        )
        self._append_ledger_entry(
            wallet_id=agent_wallet.id,
            amount=valid_amount,
            entry_type=LedgerEntryType.COMMISSION,
            balance_type=BalanceType.AVAILABLE,
            reference=ref,
            who=f"agent:{agent_id}",
            why=f"Agent commission earned for completed payment {ref}",
            action="AGENT_CREDIT_COMMISSION",
        )

    # --- Internal helpers ---

    def _get_hold(self, payment_reference: str, *, for_update: bool = False) -> HoldModel:
        stmt = select(HoldModel).where(HoldModel.payment_reference == payment_reference.strip())
        if for_update and self._supports_for_update():
            stmt = stmt.with_for_update()
        hold = self._session.scalar(stmt)
        if hold is None:
            raise HoldNotFoundError(f"Hold not found for payment {payment_reference}")
        return hold

    def _sum_balance(self, wallet_id: int, balance_type: BalanceType) -> Decimal:
        total = self._session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.balance_type == balance_type.value,
            )
        )
        return quantize_egp(to_decimal(total if total is not None else 0))

    def _append_ledger_entry(
        self,
        *,
        wallet_id: int,
        amount: Decimal,
        entry_type: LedgerEntryType,
        balance_type: BalanceType,
        reference: str,
        who: str,
        why: str,
        action: str,
        staff_user_id: int | None = None,
    ) -> LedgerEntry:
        audit = self._audit.record(
            who=who,
            why=why,
            action=action,
            target_reference=reference,
            staff_user_id=staff_user_id,
        )
        entry = LedgerEntry(
            wallet_id=wallet_id,
            audit_record_id=audit.id,
            amount=quantize_egp(amount),
            entry_type=entry_type.value,
            balance_type=balance_type.value,
            reference=reference,
        )
        self._session.add(entry)
        self._session.flush()
        return entry

    def _supports_for_update(self) -> bool:
        bind = self._session.get_bind()
        return bind is not None and bind.dialect.name != "sqlite"
