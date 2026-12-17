from collections.abc import Callable

from app.modules.billers.adapters.aquaco import AquaCoAdapter
from app.modules.billers.adapters.base import BillerAdapter
from app.modules.billers.adapters.electroco import ElectroCoAdapter
from app.modules.billers.adapters.electroco_v2 import ElectroCoV2Adapter
from app.modules.billers.adapters.netco import NetCoAdapter
from app.modules.billers.adapters.topupnet import TopUpNetAdapter
from app.modules.billers.config import BillerSettings, load_biller_settings
from app.modules.billers.errors import (
    UnknownBillerError,
    UnsupportedBillerVersionError,
)

AdapterBuilder = Callable[[BillerSettings], BillerAdapter]


def _build_electroco_adapter(settings: BillerSettings) -> BillerAdapter:
    if settings.electroco_api_version == "v1":
        return ElectroCoAdapter(
            base_url=settings.electroco_base_url,
            timeout_seconds=settings.timeout_seconds,
        )
    if settings.electroco_api_version == "v2":
        if not settings.electroco_v2_secret:
            raise ValueError("ELECTROCO_V2_SECRET must be set when ELECTROCO_API_VERSION=v2")
        return ElectroCoV2Adapter(
            base_url=settings.electroco_base_url,
            timeout_seconds=settings.timeout_seconds,
            secret=settings.electroco_v2_secret,
        )
    raise UnsupportedBillerVersionError(
        f"Unsupported ElectroCo API version: {settings.electroco_api_version}"
    )


def _build_aquaco_adapter(settings: BillerSettings) -> BillerAdapter:
    return AquaCoAdapter(
        base_url=settings.aquaco_base_url,
        timeout_seconds=settings.timeout_seconds,
    )


def _build_topupnet_adapter(settings: BillerSettings) -> BillerAdapter:
    return TopUpNetAdapter(
        base_url=settings.topupnet_base_url,
        callback_url=settings.topupnet_callback_url,
        timeout_seconds=settings.timeout_seconds,
    )


def _build_netco_adapter(settings: BillerSettings) -> BillerAdapter:
    return NetCoAdapter(batch_dir=settings.netco_batch_dir)


DEFAULT_REGISTRY: dict[str, AdapterBuilder] = {
    "ELECTROCO": _build_electroco_adapter,
    "AQUACO": _build_aquaco_adapter,
    "TOPUPNET": _build_topupnet_adapter,
    "NETCO": _build_netco_adapter,
}


class BillerFactory:
    def __init__(self, settings: BillerSettings | None = None) -> None:
        self._settings = settings if settings is not None else load_biller_settings()
        self._registry: dict[str, AdapterBuilder] = dict(DEFAULT_REGISTRY)

    def register(self, biller_code: str, builder: AdapterBuilder) -> None:
        self._registry[biller_code.strip().upper()] = builder

    def for_biller_code(self, biller_code: str) -> BillerAdapter:
        normalized_code = biller_code.strip().upper()
        builder = self._registry.get(normalized_code)
        if builder is None:
            raise UnknownBillerError(f"Unknown biller code: {biller_code}")
        return builder(self._settings)
