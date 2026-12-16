"""Hard Case 8: Adding a new biller touches only a new adapter and configuration (NFR-4).

Required outcome (Student Brief Section 2.7, NFR-4):
- A new biller (e.g. GASCO) can be integrated by adding a BillerAdapter subclass,
  registering it in BillerFactory, and adding its fee rule in DB configuration.
- Zero changes are required to Accounts/Wallet, Fees, Audit, or Payment Processing modules.
"""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from app.core.database import Base, create_db_engine, create_session_factory
from app.core.seed import seed_money_config
from app.modules.accounts.accounts_service import AccountsService
from app.modules.accounts.models import TopUpMethod
from app.modules.accounts.wallet_service import WalletService
from app.modules.audit.service import AuditService
from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.config import BillerSettings
from app.modules.billers.factory import BillerFactory
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry
from app.modules.fees.service import FeeService, ServiceDescriptor


class _GasCoAdapter(BillerAdapter):
    """Example new biller adapter added without touching any existing module."""

    def inquire(self, inquiry: BillInquiry) -> Decimal:
        assert "account_no" in inquiry.input_values
        return Decimal("120.00")

    def pay(self, request: BillerRequest) -> BillerResponse:
        return BillerResponse(
            result=BillerResult.CONFIRMED,
            biller_txn_id=f"GAS-{request.payment_reference}",
        )

    def query_status(self, reference: str) -> BillerResponse:
        return BillerResponse(
            result=BillerResult.CONFIRMED,
            biller_txn_id=f"GAS-{reference}",
        )


class _GasServiceLookup:
    def get_descriptor(self, service_id: int) -> ServiceDescriptor:
        assert service_id == 77
        return ServiceDescriptor(service_id=77, biller_id=77, category="GAS")


def test_hard_case_8_add_new_biller_via_adapter_and_config_only():
    factory = BillerFactory(
        settings=BillerSettings(
            timeout_seconds=10.0,
            electroco_base_url="http://mock-billers:8001",
            electroco_api_version="v1",
        )
    )
    factory.register("GASCO", lambda _settings: _GasCoAdapter())
    adapter = factory.for_biller_code("GASCO")

    engine = create_db_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = create_session_factory(engine)()
    try:
        seed_money_config(session)
        fees = FeeService(session, service_lookup=_GasServiceLookup())
        fees.upsert_fee_rule(category="GAS", rule_type="FIXED", fixed_fee=Decimal("3.00"))

        accounts = AccountsService(session)
        wallets = WalletService(session)
        audit = AuditService(session)

        customer = accounts.register_customer(name="Nadia", phone="01077777777")
        wallets.top_up(
            account_id=customer.id,
            amount=Decimal("200.00"),
            method=TopUpMethod.SIMULATED_CARD,
        )
        session.commit()

        amount_due = adapter.inquire(BillInquiry(input_values={"account_no": "GAS-991"}))
        fee = fees.calculate_fee(77, amount_due, datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc))
        total = amount_due + fee
        assert amount_due == Decimal("120.00")
        assert fee == Decimal("3.00")
        assert total == Decimal("123.00")

        ref = "PAY-2026-GAS-001"
        wallets.hold_funds(customer.id, ref, total)
        session.commit()

        response = adapter.pay(
            BillerRequest(
                payment_reference=ref,
                input_values={"account_no": "GAS-991"},
                amount=amount_due,
            )
        )
        assert response.result is BillerResult.CONFIRMED

        wallets.capture_hold(ref)
        wallets.credit_fee_income(ref, fee)
        session.commit()

        bal = wallets.get_balance(customer.id)
        assert bal.available == Decimal("77.00")
        assert bal.held == Decimal("0.00")
        assert audit.verify_money_movement_audit().compliant is True
    finally:
        session.close()
        engine.dispose()


def test_hard_case_8_non_biller_modules_do_not_hardcode_biller_names():
    """Verify Accounts, Fees, Audit, and Payments contain zero hardcoded biller names."""
    repo_root = Path(__file__).resolve().parents[1]
    forbidden_tokens = ("ELECTROCO", "AQUACO", "TOPUPNET", "GASCO")
    protected_dirs = [
        repo_root / "app" / "modules" / "accounts",
        repo_root / "app" / "modules" / "fees",
        repo_root / "app" / "modules" / "audit",
        repo_root / "app" / "modules" / "payments",
    ]
    for directory in protected_dirs:
        for py_file in directory.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8").upper()
            for token in forbidden_tokens:
                assert (
                    token not in content
                ), f"{py_file} should not hardcode biller {token} (violates NFR-4 / Hard Case 8)"
