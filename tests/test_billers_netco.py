from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.modules.billers.adapters.netco import (
    NetCoAdapter,
    parse_results_batch,
    write_outgoing_batch,
)
from app.modules.billers.config import BillerSettings, load_biller_settings
from app.modules.billers.errors import (
    InquiryNotSupportedError,
    StatusQueryNotSupportedError,
)
from app.modules.billers.factory import BillerFactory
from app.modules.billers.types import BillerRequest, BillerResult, BillInquiry


def test_netco_inquire_raises_not_supported() -> None:
    adapter = NetCoAdapter()
    with pytest.raises(InquiryNotSupportedError):
        adapter.inquire(BillInquiry(input_values={"customer_number": "NET-1001"}))


def test_netco_query_status_raises_not_supported() -> None:
    adapter = NetCoAdapter()
    with pytest.raises(StatusQueryNotSupportedError):
        adapter.query_status("PAY-2026-000101")


def test_write_outgoing_batch_sorts_and_formats_decimal_utf8_lf(tmp_path: Path) -> None:
    requests = [
        BillerRequest(
            payment_reference="PAY-2026-000102",
            input_values={"customer_number": "NET-2002"},
            amount=Decimal("42.5"),
        ),
        BillerRequest(
            payment_reference="PAY-2026-000101",
            input_values={"account_number": "NET-1001"},
            amount=Decimal("150.00"),
        ),
    ]

    out_path = write_outgoing_batch(requests, "2026-12-17", tmp_path)

    assert out_path == tmp_path / "netco_outgoing_2026-12-17.csv"
    raw_bytes = out_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" not in raw_bytes
    assert raw_bytes.decode("utf-8") == (
        "payment_reference,account_number,amount\n"
        "PAY-2026-000101,NET-1001,150.00\n"
        "PAY-2026-000102,NET-2002,42.50\n"
    )


def test_write_outgoing_batch_accepts_date_object(tmp_path: Path) -> None:
    req = BillerRequest(
        payment_reference="PAY-2026-000103",
        input_values={"account_number": "NET-3003"},
        amount=Decimal("99.95"),
    )
    out_path = write_outgoing_batch([req], date(2026, 12, 18), tmp_path)
    assert out_path.name == "netco_outgoing_2026-12-18.csv"


@pytest.mark.parametrize(
    ("payment_reference", "input_values", "amount"),
    [
        ("", {"account_number": "NET-1001"}, Decimal("10.00")),
        ("PAY-1", {}, Decimal("10.00")),
        ("PAY-1", {"account_number": "   "}, Decimal("10.00")),
        ("PAY-1", {"account_number": "A", "customer_number": "B"}, Decimal("10.00")),
        ("PAY-1", {"account_number": "NET-1001"}, Decimal("0.00")),
        ("PAY-1", {"account_number": "NET-1001"}, Decimal("-5.00")),
        ("PAY-1", {"account_number": "NET-1001"}, Decimal("10.123")),
        ("PAY-1", {"account_number": "NET-1001"}, Decimal("NaN")),
        ("PAY-1", {"account_number": "NET-1001"}, 10.0),  # type: ignore[arg-type]
    ],
)
def test_write_outgoing_batch_rejects_invalid_requests(
    tmp_path: Path,
    payment_reference: str,
    input_values: dict[str, str],
    amount: Decimal,
) -> None:
    req = BillerRequest(
        payment_reference=payment_reference,
        input_values=input_values,
        amount=amount,
    )
    with pytest.raises(ValueError):
        write_outgoing_batch([req], "2026-12-17", tmp_path)


def test_write_outgoing_batch_rejects_duplicate_reference_and_bad_date(tmp_path: Path) -> None:
    req = BillerRequest(
        payment_reference="PAY-2026-000101",
        input_values={"account_number": "NET-1001"},
        amount=Decimal("10.00"),
    )
    with pytest.raises(ValueError, match="Duplicate"):
        write_outgoing_batch([req, req], "2026-12-17", tmp_path)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        write_outgoing_batch([req], "17-12-2026", tmp_path)


def test_netco_pay_queues_and_deduplicates_in_outgoing_csv(tmp_path: Path) -> None:
    adapter = NetCoAdapter(batch_dir=tmp_path, batch_date="2026-12-17")
    req_b = BillerRequest(
        payment_reference="PAY-2026-000202",
        input_values={"customer_number": "NET-202"},
        amount=Decimal("200.00"),
    )
    req_a = BillerRequest(
        payment_reference="PAY-2026-000201",
        input_values={"account_number": "NET-201"},
        amount=Decimal("75.25"),
    )

    assert adapter.pay(req_b).result is BillerResult.ACCEPTED
    assert adapter.pay(req_a).result is BillerResult.ACCEPTED
    assert adapter.pay(req_a).result is BillerResult.ACCEPTED

    out_path = tmp_path / "netco_outgoing_2026-12-17.csv"
    assert out_path.read_text(encoding="utf-8") == (
        "payment_reference,account_number,amount\n"
        "PAY-2026-000201,NET-201,75.25\n"
        "PAY-2026-000202,NET-202,200.00\n"
    )

    conflicting = BillerRequest(
        payment_reference="PAY-2026-000201",
        input_values={"account_number": "NET-201"},
        amount=Decimal("80.00"),
    )
    with pytest.raises(ValueError, match="conflicting"):
        adapter.pay(conflicting)


def test_parse_results_batch_maps_confirmed_refused_and_non_terminal(tmp_path: Path) -> None:
    csv_path = tmp_path / "netco_results_2026-12-17.csv"
    csv_path.write_text(
        "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
        "PAY-2026-000001,NET-1,350.00,SUCCESS,NC-882019,\n"
        "PAY-2026-000002,NET-2,500.00,FAILED,NC-882020,SUBSCRIBER_ACCOUNT_CLOSED\n"
        "PAY-2026-000003,NET-3,120.00,PENDING,,AWAITING_SETTLEMENT\n"
        "PAY-2026-000004,NET-4,90.00,UNKNOWN,,\n"
        "PAY-2026-000005,NET-5,45.00,,,\n",
        encoding="utf-8",
    )

    parsed = parse_results_batch(csv_path)
    by_ref = dict(parsed)

    assert len(parsed) == 5
    confirmed = by_ref["PAY-2026-000001"]
    assert confirmed.result is BillerResult.CONFIRMED
    assert confirmed.biller_txn_id == "NC-882019"
    assert confirmed.error_code is None
    assert confirmed.failure_reason is None

    refused = by_ref["PAY-2026-000002"]
    assert refused.result is BillerResult.REFUSED
    assert refused.biller_txn_id == "NC-882020"
    assert refused.error_code == "SUBSCRIBER_ACCOUNT_CLOSED"
    assert refused.failure_reason == "NetCo refused payment: SUBSCRIBER_ACCOUNT_CLOSED"

    pending = by_ref["PAY-2026-000003"]
    assert pending.result is BillerResult.NO_ANSWER
    assert pending.error_code == "PENDING"
    assert pending.failure_reason == "AWAITING_SETTLEMENT"

    unknown = by_ref["PAY-2026-000004"]
    assert unknown.result is BillerResult.NO_ANSWER
    assert unknown.error_code == "UNKNOWN"

    missing = by_ref["PAY-2026-000005"]
    assert missing.result is BillerResult.NO_ANSWER
    assert missing.error_code == "MISSING_STATUS"


@pytest.mark.parametrize(
    "content",
    [
        "",
        "payment_reference,amount\nPAY-1,10.00\n",
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,not-a-number,SUCCESS,NC-1,\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,-10.00,SUCCESS,NC-1,\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,10.555,SUCCESS,NC-1,\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,1_000.00,SUCCESS,NC-1,\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,1e2,SUCCESS,NC-1,\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,10.00,SUCCESS,NC-1,,EXTRA\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,10.00,SUCCESS\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            ",NET-1,10.00,SUCCESS,NC-1,\n"
        ),
        (
            "payment_reference,account_number,amount,status,biller_reference,failure_reason\n"
            "PAY-1,NET-1,10.00,SUCCESS,NC-1,\n"
            "PAY-1,NET-1,10.00,FAILED,,DUP\n"
        ),
    ],
)
def test_parse_results_batch_rejects_malformed_csv(tmp_path: Path, content: str) -> None:
    csv_path = tmp_path / "netco_results_2026-12-17.csv"
    csv_path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        parse_results_batch(csv_path)


def test_factory_returns_netco_adapter_with_configured_batch_dir(tmp_path: Path) -> None:
    settings = BillerSettings(
        timeout_seconds=10.0,
        electroco_base_url="http://mock-billers:8001",
        electroco_api_version="v1",
        netco_batch_dir=str(tmp_path),
    )
    adapter = BillerFactory(settings=settings).for_biller_code("netco")
    assert isinstance(adapter, NetCoAdapter)
    assert adapter.batch_dir == tmp_path


def test_load_biller_settings_netco_batch_dir_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NETCO_BATCH_DIR", raising=False)
    assert load_biller_settings().netco_batch_dir == "data/netco"

    monkeypatch.setenv("NETCO_BATCH_DIR", "   ")
    assert load_biller_settings().netco_batch_dir == "data/netco"

    monkeypatch.setenv("NETCO_BATCH_DIR", "  /var/paylink/netco  ")
    assert load_biller_settings().netco_batch_dir == "/var/paylink/netco"
