import argparse
import json
from pathlib import Path
from typing import Any

import httpx


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate a mock biller settlement CSV via the mock-billers API."
    )
    parser.add_argument("--biller", required=True, help="Biller code (e.g. ELECTROCO).")
    parser.add_argument("--date", required=True, help="Business date (YYYY-MM-DD).")
    parser.add_argument(
        "--anomalies-file",
        default=None,
        help="Optional path to a JSON file containing a list of anomaly objects.",
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:8001",
        help="Base URL for the mock-billers service.",
    )
    parser.add_argument(
        "--out-dir",
        default=".",
        help="Directory where the generated CSV file will be written.",
    )
    return parser


def _load_anomalies(anomalies_file: str | None) -> list[Any]:
    if anomalies_file is None:
        return []
    raw_text = Path(anomalies_file).read_text(encoding="utf-8")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, list):
        raise ValueError("Anomalies file must contain a JSON list.")
    return parsed


def main(argv: list[str] | None = None, client: httpx.Client | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        anomalies = _load_anomalies(args.anomalies_file)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"INVALID_ANOMALIES_FILE: {exc}")
        return 1

    url = f"{args.base_url.rstrip('/')}/mock/settlement/generate"
    payload = {
        "biller_code": args.biller,
        "business_date": args.date,
        "anomalies": anomalies,
    }

    try:
        if client is not None:
            response = client.post(url, json=payload)
        else:
            with httpx.Client(timeout=10.0) as managed_client:
                response = managed_client.post(url, json=payload)
    except httpx.HTTPError:
        print("MOCK_BILLERS_UNREACHABLE")
        return 1

    if response.status_code != 200:
        try:
            body = response.json()
        except ValueError:
            body = {}
        error_code = (
            body.get("error_code", f"HTTP_{response.status_code}")
            if isinstance(body, dict)
            else f"HTTP_{response.status_code}"
        )
        print(error_code)
        return 1

    data = response.json()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    output_path = out_dir / data["filename"]
    output_path.write_text(data["csv"], encoding="utf-8", newline="\n")
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
