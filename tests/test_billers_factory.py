from decimal import Decimal

import pytest

from app.modules.billers.adapters.aquaco import AquaCoAdapter
from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.adapters.electroco import ElectroCoAdapter
from app.modules.billers.adapters.electroco_v2 import ElectroCoV2Adapter
from app.modules.billers.config import BillerSettings, load_biller_settings
from app.modules.billers.errors import UnknownBillerError, UnsupportedBillerVersionError
from app.modules.billers.factory import BillerFactory
from app.modules.billers.types import BillerRequest, BillerResponse, BillerResult, BillInquiry


class DummyWaterAdapter(BillerAdapter):
    def inquire(self, inquiry: BillInquiry) -> Decimal:
        return Decimal("200.00")

    def pay(self, request: BillerRequest) -> BillerResponse:
        return BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="AQ-1")

    def query_status(self, reference: str) -> BillerResponse:
        return BillerResponse(result=BillerResult.CONFIRMED, biller_txn_id="AQ-1")


def test_factory_returns_electroco_adapter() -> None:
    factory = BillerFactory()
    adapter = factory.for_biller_code("electroco")
    assert isinstance(adapter, ElectroCoAdapter)


def test_factory_returns_aquaco_adapter() -> None:
    factory = BillerFactory()
    adapter = factory.for_biller_code("aquaco")
    assert isinstance(adapter, AquaCoAdapter)


def test_factory_builds_topupnet_adapter() -> None:
    from app.modules.billers.adapters.topupnet import TopUpNetAdapter
    from app.modules.billers.factory import BillerFactory

    adapter = BillerFactory().for_biller_code("TOPUPNET")
    assert isinstance(adapter, TopUpNetAdapter)


def test_factory_unknown_biller_code_raises() -> None:
    factory = BillerFactory()
    with pytest.raises(UnknownBillerError):
        factory.for_biller_code("UNKNOWN_BILLER")


def test_factory_register_adds_new_biller_code() -> None:
    factory = BillerFactory()
    factory.register("aquaco", lambda _settings: DummyWaterAdapter())
    adapter = factory.for_biller_code("AQUACO")
    assert isinstance(adapter, DummyWaterAdapter)


def test_factory_returns_electroco_v2_adapter() -> None:
    settings = BillerSettings(
        timeout_seconds=10.0,
        electroco_base_url="http://mock-billers:8001",
        electroco_api_version="v2",
        electroco_v2_secret="test-secret",
    )
    factory = BillerFactory(settings=settings)
    adapter = factory.for_biller_code("ELECTROCO")
    assert isinstance(adapter, ElectroCoV2Adapter)


def test_factory_electroco_v2_requires_secret() -> None:
    settings = BillerSettings(
        timeout_seconds=10.0,
        electroco_base_url="http://mock-billers:8001",
        electroco_api_version="v2",
        electroco_v2_secret="",
    )
    factory = BillerFactory(settings=settings)
    with pytest.raises(ValueError, match="ELECTROCO_V2_SECRET"):
        factory.for_biller_code("ELECTROCO")


def test_factory_unsupported_electroco_version_raises() -> None:
    settings = BillerSettings(
        timeout_seconds=10.0,
        electroco_base_url="http://mock-billers:8001",
        electroco_api_version="v3",
    )
    factory = BillerFactory(settings=settings)
    with pytest.raises(UnsupportedBillerVersionError):
        factory.for_biller_code("ELECTROCO")


def test_load_biller_settings_timeout_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BILLER_TIMEOUT_SECONDS", raising=False)
    default_settings = load_biller_settings()
    assert default_settings.timeout_seconds == 10.0

    monkeypatch.setenv("BILLER_TIMEOUT_SECONDS", "4.5")
    custom_settings = load_biller_settings()
    assert custom_settings.timeout_seconds == 4.5


@pytest.mark.parametrize("bad_value", ["not-a-number", "0", "-3", ""])
def test_load_biller_settings_invalid_timeout_raises(
    monkeypatch: pytest.MonkeyPatch,
    bad_value: str,
) -> None:
    monkeypatch.setenv("BILLER_TIMEOUT_SECONDS", bad_value)
    with pytest.raises(ValueError, match="BILLER_TIMEOUT_SECONDS"):
        load_biller_settings()


def test_load_biller_settings_electroco_v2_secret_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ELECTROCO_V2_SECRET", raising=False)
    default_settings = load_biller_settings()
    assert default_settings.electroco_v2_secret == ""

    monkeypatch.setenv("ELECTROCO_V2_SECRET", "  my-v2-secret  ")
    custom_settings = load_biller_settings()
    assert custom_settings.electroco_v2_secret == "my-v2-secret"
