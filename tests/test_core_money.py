"""Unit tests for app/core money helpers, settings, and domain errors."""

from decimal import Decimal

import pytest

from app.core.config import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_FEE_RULES,
    DEFAULT_LIMIT_POLICIES,
    DEFAULT_VELOCITY_POLICY,
    load_app_settings,
)
from app.core.errors import InsufficientFundsError, PayLinkError
from app.core.money import ensure_non_negative, ensure_positive, format_egp, quantize_egp


def test_money_helpers_quantize_and_format():
    assert quantize_egp(Decimal("350.005")) == Decimal("350.01")
    assert format_egp(Decimal("350")) == "350.00"
    assert ensure_positive("10.5") == Decimal("10.50")
    assert ensure_non_negative(0) == Decimal("0.00")


def test_money_helpers_reject_float_and_invalid_values():
    with pytest.raises(TypeError):
        quantize_egp(350.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        quantize_egp(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ensure_positive(Decimal("0.00"))
    with pytest.raises(ValueError):
        ensure_non_negative(Decimal("-1.00"))


def test_default_config_matches_section_2_6():
    settings = load_app_settings()
    assert settings.timezone == "Africa/Cairo"
    assert DEFAULT_COMMISSION_RATE == Decimal("0.4000")
    assert len(DEFAULT_LIMIT_POLICIES) == 2
    assert DEFAULT_VELOCITY_POLICY == {"max_payments": 5, "window_seconds": 60, "block_minutes": 10}
    assert len(DEFAULT_FEE_RULES) == 4


def test_domain_error_attributes():
    err = InsufficientFundsError("not enough funds")
    assert isinstance(err, PayLinkError)
    assert err.code == "INSUFFICIENT_FUNDS"
    assert err.status_code == 422
