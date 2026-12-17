import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mock_billers import aquaco_store, store, topupnet_store
from mock_billers.aquaco_store import AquaCoPayment
from mock_billers.routers import settlement as settlement_router
from mock_billers.settlement import SettlementError, generate_settlement
from mock_billers.store import ElectroCoPayment
from scripts.generate_settlement import main as cli_main

HEADER = "payment_reference,amount,biller_reference,settled_at"


@pytest.fixture(autouse=True)
def clean_stores() -> Generator[None, None, None]:
    store.reset_store()
    aquaco_store.reset_store()
    topupnet_store.reset_store()
    yield
    store.reset_store()
    aquaco_store.reset_store()
    topupnet_store.reset_store()


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(settlement_router.router)
    return TestClient(app)


def _add_electroco(
    reference: str,
    amount: Decimal,
    status: str = "confirmed",
    biller_txn_id: str | None = "EC-20261210-88412",
    confirmed_at: datetime | None = None,
) -> None:
    store.save_payment(
        ElectroCoPayment(
            reference=reference,
            meter="1234567890",
            amount=amount,
            status=status,
            biller_txn_id=biller_txn_id,
            error_code=None,
            ready_at=None,
            confirmed_at=confirmed_at,
        )
    )


def _add_aquaco(
    external_ref: str,
    paid_amount: Decimal,
    result_code: str = "00",
    receipt_no: str | None = "AQ-10001",
) -> None:
    aquaco_store.save_payment(
        AquaCoPayment(
            external_ref=external_ref,
            account_ref="ACC-001",
            paid_amount=paid_amount,
            currency_code="EGP",
            result_code=result_code,
            receipt_no=receipt_no,
            status_text="PAID" if result_code == "00" else "FAILED",
            failure_detail=None if result_code == "00" else "DECLINED",
        )
    )


def _add_topupnet(
    payment_reference: str,
    amount_egp: Decimal,
    status: str = "success",
    processed_at: str | None = "2026-12-10T12:15:30+02:00",
) -> str:
    record = topupnet_store.create_topup(
        payment_reference=payment_reference,
        phone_number="01012345678",
        amount_egp=amount_egp,
    )
    if status != "pending":
        topupnet_store.finalize_topup(
            payment_reference=payment_reference,
            status=status,
            reason="SUBSCRIBER_BARRED" if status == "failed" else None,
            processed_at=processed_at or "",
        )
    return record.biller_txn_id


def test_electroco_confirmed_payment_exact_header_and_row(client: TestClient) -> None:
    confirmed_at = datetime(2026, 12, 10, 12, 15, 30, tzinfo=timezone(timedelta(hours=2)))
    _add_electroco(
        reference="PAY-2026-000001",
        amount=Decimal("350.00"),
        status="confirmed",
        biller_txn_id="EC-20261210-88412",
        confirmed_at=confirmed_at,
    )

    response = client.post(
        "/mock/settlement/generate",
        json={
            "biller_code": "ELECTROCO",
            "business_date": "2026-12-10",
            "anomalies": [],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["biller_code"] == "ELECTROCO"
    assert body["business_date"] == "2026-12-10"
    assert body["filename"] == "settlement_electroco_2026-12-10.csv"
    assert body["row_count"] == 1
    assert body["csv"].splitlines() == [
        HEADER,
        "PAY-2026-000001,350.00,EC-20261210-88412,2026-12-10T10:15:30Z",
    ]


def test_aquaco_confirmed_payment_exact_header_and_row() -> None:
    _add_aquaco(
        external_ref="PAY-2026-000002",
        paid_amount=Decimal("180.5"),
        result_code="00",
        receipt_no="AQ-88412",
    )

    result = generate_settlement("aquaco", "2026-12-10")

    assert result.filename == "settlement_aquaco_2026-12-10.csv"
    assert result.row_count == 1
    assert result.csv.splitlines() == [
        HEADER,
        "PAY-2026-000002,180.50,AQ-88412,2026-12-10T12:00:00Z",
    ]


def test_topupnet_confirmed_payment_exact_header_and_row() -> None:
    txn_id = _add_topupnet(
        payment_reference="PAY-2026-000003",
        amount_egp=Decimal("100"),
        status="success",
        processed_at="2026-12-10T12:15:30+02:00",
    )

    result = generate_settlement("TopUpNet", "2026-12-10")

    assert result.filename == "settlement_topupnet_2026-12-10.csv"
    assert result.row_count == 1
    assert result.csv.splitlines() == [
        HEADER,
        f"PAY-2026-000003,100.00,{txn_id},2026-12-10T10:15:30Z",
    ]


def test_non_confirmed_payments_are_excluded() -> None:
    _add_electroco("PAY-EC-REFUSED", Decimal("50.00"), status="refused", biller_txn_id=None)
    _add_electroco("PAY-EC-PROC", Decimal("60.00"), status="processing", biller_txn_id="EC-P")
    _add_aquaco("PAY-AQ-BAD", Decimal("70.00"), result_code="91", receipt_no=None)
    _add_topupnet("PAY-TUN-PEND", Decimal("80.00"), status="pending", processed_at=None)
    _add_topupnet("PAY-TUN-FAIL", Decimal("90.00"), status="failed")

    assert generate_settlement("ELECTROCO", "2026-12-10").csv.splitlines() == [HEADER]
    assert generate_settlement("AQUACO", "2026-12-10").csv.splitlines() == [HEADER]
    assert generate_settlement("TOPUPNET", "2026-12-10").csv.splitlines() == [HEADER]


def test_rows_are_sorted_by_payment_reference() -> None:
    ts = datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC)
    _add_electroco("PAY-2026-000010", Decimal("10.00"), biller_txn_id="EC-10", confirmed_at=ts)
    _add_electroco("PAY-2026-000002", Decimal("20.00"), biller_txn_id="EC-2", confirmed_at=ts)
    _add_electroco("PAY-2026-000005", Decimal("30.00"), biller_txn_id="EC-5", confirmed_at=ts)

    lines = generate_settlement("ELECTROCO", "2026-12-10").csv.splitlines()
    assert [line.split(",")[0] for line in lines[1:]] == [
        "PAY-2026-000002",
        "PAY-2026-000005",
        "PAY-2026-000010",
    ]


def test_amount_mismatch_overrides_existing_row() -> None:
    _add_electroco("PAY-2026-000004", Decimal("200.00"), biller_txn_id="EC-4")

    result = generate_settlement(
        "ELECTROCO",
        "2026-12-10",
        anomalies=[
            {
                "type": "AMOUNT_MISMATCH",
                "payment_reference": "PAY-2026-000004",
                "override_amount": "120.00",
            }
        ],
    )

    assert result.csv.splitlines() == [
        HEADER,
        "PAY-2026-000004,120.00,EC-4,2026-12-10T12:00:00Z",
    ]


def test_completed_but_missing_removes_existing_row() -> None:
    _add_electroco("PAY-2026-000001", Decimal("100.00"), biller_txn_id="EC-1")
    _add_electroco("PAY-2026-000002", Decimal("200.00"), biller_txn_id="EC-2")

    result = generate_settlement(
        "ELECTROCO",
        "2026-12-10",
        anomalies=[{"type": "COMPLETED_BUT_MISSING", "payment_reference": "PAY-2026-000001"}],
    )

    assert result.row_count == 1
    assert [line.split(",")[0] for line in result.csv.splitlines()[1:]] == ["PAY-2026-000002"]


def test_failed_but_in_file_keeps_existing_row_unchanged() -> None:
    _add_aquaco("PAY-2026-000005", Decimal("150.00"), receipt_no="AQ-5")

    result = generate_settlement(
        "AQUACO",
        "2026-12-10",
        anomalies=[
            {
                "type": "FAILED_BUT_IN_FILE",
                "payment_reference": "PAY-2026-000005",
                "amount": "999.00",
            }
        ],
    )

    assert result.row_count == 1
    assert result.csv.splitlines() == [
        HEADER,
        "PAY-2026-000005,150.00,AQ-5,2026-12-10T12:00:00Z",
    ]


def test_not_found_in_paylink_appends_default_synthetic_row() -> None:
    result = generate_settlement(
        "TOPUPNET",
        "2026-12-10",
        anomalies=[{"type": "NOT_FOUND_IN_PAYLINK"}],
    )

    assert result.row_count == 1
    assert result.csv.splitlines() == [
        HEADER,
        "PAY-2026-999999,99.00,TUN-UNKNOWN,2026-12-10T23:59:00Z",
    ]


def test_hard_case_7_failed_payment_listed_in_settlement_file(client: TestClient) -> None:
    _add_topupnet("PAY-2026-000005", Decimal("200.00"), status="failed")

    response = client.post(
        "/mock/settlement/generate",
        json={
            "biller_code": "TOPUPNET",
            "business_date": "2026-12-10",
            "anomalies": [
                {
                    "type": "FAILED_BUT_IN_FILE",
                    "payment_reference": "PAY-2026-000005",
                    "amount": "200.00",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json()["row_count"] == 1
    assert response.json()["csv"].splitlines() == [
        HEADER,
        "PAY-2026-000005,200.00,TUN-FAILED-IN-FILE,2026-12-10T12:00:00Z",
    ]


@pytest.mark.parametrize(
    ("biller_code", "business_date", "anomalies", "expected_code"),
    [
        ("UNKNOWN", "2026-12-10", [], "UNSUPPORTED_BILLER"),
        ("ELECTROCO", "2026-13-45", [], "INVALID_BUSINESS_DATE"),
        ("ELECTROCO", "20261210", [], "INVALID_BUSINESS_DATE"),
        ("ELECTROCO", "2026-12-10", [{"type": "BOGUS"}], "UNKNOWN_ANOMALY_TYPE"),
        ("ELECTROCO", "2026-12-10", ["not-an-object"], "INVALID_ANOMALY"),
        (
            "ELECTROCO",
            "2026-12-10",
            [
                {
                    "type": "AMOUNT_MISMATCH",
                    "payment_reference": "PAY-2026-000001",
                    "override_amount": "1e30",
                }
            ],
            "INVALID_AMOUNT",
        ),
        (
            "ELECTROCO",
            "2026-12-10",
            [
                {
                    "type": "AMOUNT_MISMATCH",
                    "payment_reference": "PAY-2026-000001",
                    "override_amount": "0.001",
                }
            ],
            "INVALID_AMOUNT",
        ),
        (
            "ELECTROCO",
            "2026-12-10",
            [
                {
                    "type": "AMOUNT_MISMATCH",
                    "payment_reference": "PAY-MISSING",
                    "override_amount": "10.00",
                }
            ],
            "ANOMALY_TARGET_NOT_FOUND",
        ),
        (
            "ELECTROCO",
            "2026-12-10",
            [{"type": "COMPLETED_BUT_MISSING", "payment_reference": "PAY-MISSING"}],
            "ANOMALY_TARGET_NOT_FOUND",
        ),
        (
            "ELECTROCO",
            "2026-12-10",
            [{"type": "NOT_FOUND_IN_PAYLINK", "payment_reference": "PAY-2026-000001"}],
            "ANOMALY_REFERENCE_EXISTS",
        ),
        (
            "ELECTROCO",
            "2026-12-10",
            [{"type": "NOT_FOUND_IN_PAYLINK"}, {"type": "NOT_FOUND_IN_PAYLINK"}],
            "ANOMALY_REFERENCE_EXISTS",
        ),
    ],
)
def test_settlement_errors_return_422_shape(
    client: TestClient,
    biller_code: str,
    business_date: str,
    anomalies: list[object],
    expected_code: str,
) -> None:
    _add_electroco("PAY-2026-000001", Decimal("100.00"), biller_txn_id="EC-1")

    with pytest.raises(SettlementError) as exc_info:
        generate_settlement(biller_code, business_date, anomalies)
    assert exc_info.value.error_code == expected_code

    response = client.post(
        "/mock/settlement/generate",
        json={
            "biller_code": biller_code,
            "business_date": business_date,
            "anomalies": anomalies,
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == expected_code
    assert isinstance(body["message"], str) and body["message"]


def test_cli_writes_utf8_lf_file_and_returns_zero(
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _add_electroco("PAY-2026-000001", Decimal("350.00"), biller_txn_id="EC-1")
    anomalies_path = tmp_path / "anomalies.json"
    anomalies_path.write_text(
        json.dumps([{"type": "NOT_FOUND_IN_PAYLINK"}]),
        encoding="utf-8",
    )

    exit_code = cli_main(
        [
            "--biller",
            "ELECTROCO",
            "--date",
            "2026-12-10",
            "--anomalies-file",
            str(anomalies_path),
            "--out-dir",
            str(tmp_path),
        ],
        client=client,
    )

    assert exit_code == 0
    output_file = tmp_path / "settlement_electroco_2026-12-10.csv"
    assert output_file.exists()
    raw_bytes = output_file.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw_bytes
    assert raw_bytes.decode("utf-8").splitlines() == [
        HEADER,
        "PAY-2026-000001,350.00,EC-1,2026-12-10T12:00:00Z",
        "PAY-2026-999999,99.00,EC-UNKNOWN,2026-12-10T23:59:00Z",
    ]
    assert str(output_file) in capsys.readouterr().out


def test_cli_returns_one_and_prints_error_code_on_422(
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = cli_main(
        [
            "--biller",
            "NO_SUCH_BILLER",
            "--date",
            "2026-12-10",
            "--out-dir",
            str(tmp_path),
        ],
        client=client,
    )

    assert exit_code == 1
    assert "UNSUPPORTED_BILLER" in capsys.readouterr().out


def test_cli_reports_unreachable_mock(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def raise_connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    with httpx.Client(transport=httpx.MockTransport(raise_connect_error)) as unreachable_client:
        exit_code = cli_main(
            [
                "--biller",
                "ELECTROCO",
                "--date",
                "2026-12-10",
                "--out-dir",
                str(tmp_path),
            ],
            client=unreachable_client,
        )

    assert exit_code == 1
    assert "MOCK_BILLERS_UNREACHABLE" in capsys.readouterr().out
