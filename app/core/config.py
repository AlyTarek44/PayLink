"""Application settings and default seed configuration."""

import os
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class AppSettings:
    """Environment-backed settings shared across PayLink modules."""

    database_url: str
    timezone: str = "Africa/Cairo"
    paylink_account_name: str = "PayLink System Account"


def load_app_settings() -> AppSettings:
    """Load application settings from environment variables."""
    database_url = os.getenv(
        "DATABASE_URL",
        "sqlite+pysqlite:///./paylink_dev.db",
    ).strip()
    timezone = os.getenv("APP_TIMEZONE", "Africa/Cairo").strip() or "Africa/Cairo"
    paylink_account_name = (
        os.getenv("PAYLINK_ACCOUNT_NAME", "PayLink System Account").strip()
        or "PayLink System Account"
    )
    return AppSettings(
        database_url=database_url,
        timezone=timezone,
        paylink_account_name=paylink_account_name,
    )


# Seed defaults from Section 2.6 of the PayLink Student Brief.
# Persisted in database configuration tables so admins can update them without redeploying (FR-24).
DEFAULT_LIMIT_POLICIES: tuple[dict[str, object], ...] = (
    {
        "verification_level": "BASIC",
        "daily_limit": Decimal("5000.00"),
        "min_payment": Decimal("5.00"),
        "max_payment": Decimal("10000.00"),
    },
    {
        "verification_level": "VERIFIED",
        "daily_limit": Decimal("30000.00"),
        "min_payment": Decimal("5.00"),
        "max_payment": Decimal("10000.00"),
    },
)

DEFAULT_VELOCITY_POLICY: dict[str, int] = {
    "max_payments": 5,
    "window_seconds": 60,
    "block_minutes": 10,
}

DEFAULT_COMMISSION_RATE = Decimal("0.4000")

DEFAULT_FEE_RULES: tuple[dict[str, object], ...] = (
    {
        "category": "ELECTRICITY",
        "rule_type": "FIXED",
        "fixed_fee": Decimal("2.50"),
    },
    {
        "category": "WATER",
        "rule_type": "FIXED",
        "fixed_fee": Decimal("2.50"),
    },
    {
        "category": "MOBILE_TOP_UP",
        "rule_type": "PERCENTAGE",
        "rate": Decimal("0.0150"),
        "minimum_fee": Decimal("1.00"),
    },
    {
        "category": "INTERNET",
        "rule_type": "TIERED",
        "tiers": (
            {"up_to_amount": Decimal("200.00"), "fee": Decimal("2.00")},
            {"up_to_amount": None, "fee": Decimal("4.00")},
        ),
    },
)
