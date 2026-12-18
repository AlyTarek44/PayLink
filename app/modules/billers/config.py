import math
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class BillerSettings:
    timeout_seconds: float
    electroco_base_url: str
    electroco_api_version: str
    aquaco_base_url: str = "http://mock-billers:8001"
    topupnet_base_url: str = "http://mock-billers:8001"
    topupnet_callback_url: str = "http://api:8000/api/v1/callbacks/topupnet"
    topupnet_callback_token: str = ""
    retry_delays_seconds: tuple[int, ...] = (60, 300, 900)
    electroco_v2_secret: str = ""
    netco_batch_dir: str = "data/netco"


def _parse_retry_delays(raw_value: str) -> tuple[int, ...]:
    stripped = raw_value.strip()
    if not stripped:
        raise ValueError(f"BILLER_RETRY_DELAYS_SECONDS must not be empty, got {raw_value!r}")
    delays: list[int] = []
    for part in stripped.split(","):
        item = part.strip()
        if not item:
            raise ValueError(
                "BILLER_RETRY_DELAYS_SECONDS must contain only positive integers, "
                f"got {raw_value!r}"
            )
        try:
            delay = int(item)
        except ValueError as exc:
            raise ValueError(
                "BILLER_RETRY_DELAYS_SECONDS must contain only positive integers, "
                f"got {raw_value!r}"
            ) from exc
        if delay <= 0:
            raise ValueError(
                f"BILLER_RETRY_DELAYS_SECONDS values must be greater than 0, got {raw_value!r}"
            )
        delays.append(delay)
    return tuple(delays)


def load_biller_settings() -> BillerSettings:
    raw_timeout = os.getenv("BILLER_TIMEOUT_SECONDS", "10")
    try:
        timeout_seconds = float(raw_timeout)
    except ValueError as exc:
        raise ValueError(
            f"BILLER_TIMEOUT_SECONDS must be a positive number, got {raw_timeout!r}"
        ) from exc

    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError(f"BILLER_TIMEOUT_SECONDS must be greater than 0, got {raw_timeout!r}")

    electroco_base_url = os.getenv("ELECTROCO_BASE_URL", "http://mock-billers:8001").strip()
    electroco_api_version = os.getenv("ELECTROCO_API_VERSION", "v1").strip().lower()
    electroco_v2_secret = os.getenv("ELECTROCO_V2_SECRET", "").strip()
    aquaco_base_url = os.getenv("AQUACO_BASE_URL", "http://mock-billers:8001").strip()
    topupnet_base_url = os.getenv("TOPUPNET_BASE_URL", "http://mock-billers:8001").strip()
    topupnet_callback_url = os.getenv(
        "TOPUPNET_CALLBACK_URL", "http://api:8000/api/v1/callbacks/topupnet"
    ).strip()
    retry_delays_seconds = _parse_retry_delays(
        os.getenv("BILLER_RETRY_DELAYS_SECONDS", "60,300,900")
    )
    netco_batch_dir = os.getenv("NETCO_BATCH_DIR", "data/netco").strip() or "data/netco"
    topupnet_callback_token = os.getenv("TOPUPNET_CALLBACK_TOKEN", "").strip()

    return BillerSettings(
        timeout_seconds=timeout_seconds,
        electroco_base_url=electroco_base_url,
        electroco_api_version=electroco_api_version,
        aquaco_base_url=aquaco_base_url,
        topupnet_base_url=topupnet_base_url,
        topupnet_callback_url=topupnet_callback_url,
        retry_delays_seconds=retry_delays_seconds,
        electroco_v2_secret=electroco_v2_secret,
        netco_batch_dir=netco_batch_dir,
        topupnet_callback_token=topupnet_callback_token,
    )
