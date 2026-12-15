import math
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class BillerSettings:
    timeout_seconds: float
    electroco_base_url: str
    electroco_api_version: str
    aquaco_base_url: str = "http://mock-billers:8001"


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
    aquaco_base_url = os.getenv("AQUACO_BASE_URL", "http://mock-billers:8001").strip()

    return BillerSettings(
        timeout_seconds=timeout_seconds,
        electroco_base_url=electroco_base_url,
        electroco_api_version=electroco_api_version,
        aquaco_base_url=aquaco_base_url,
    )
