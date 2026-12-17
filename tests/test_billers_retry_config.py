import pytest

from app.modules.billers.config import load_biller_settings


def test_retry_delays_default_when_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BILLER_RETRY_DELAYS_SECONDS", raising=False)

    settings = load_biller_settings()

    assert settings.retry_delays_seconds == (60, 300, 900)


def test_retry_delays_accepts_valid_custom_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BILLER_RETRY_DELAYS_SECONDS", "30, 120, 600")

    settings = load_biller_settings()

    assert settings.retry_delays_seconds == (30, 120, 600)


@pytest.mark.parametrize("raw_value", ["abc", "0", "-5", "", "   ", "60,0", "60,-5", "60,"])
def test_retry_delays_rejects_invalid_values(
    monkeypatch: pytest.MonkeyPatch, raw_value: str
) -> None:
    monkeypatch.setenv("BILLER_RETRY_DELAYS_SECONDS", raw_value)

    with pytest.raises(ValueError, match="BILLER_RETRY_DELAYS_SECONDS"):
        load_biller_settings()
