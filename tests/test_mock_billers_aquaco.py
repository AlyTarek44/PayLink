import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from mock_billers import aquaco_store
from mock_billers.main import app
from mock_billers.routers import aquaco

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
AQ_NS = "http://aquaco.eg/billing"


@pytest.fixture(autouse=True)
def clean_aquaco_state(monkeypatch: pytest.MonkeyPatch) -> None:
    aquaco_store.reset_store()
    monkeypatch.setattr(aquaco, "DEFAULT_DELAY_MS", 0)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _soap_envelope(inner: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<soap:Envelope xmlns:soap="{SOAP_NS}" xmlns:aq="{AQ_NS}">'
        f"<soap:Body>{inner}</soap:Body>"
        "</soap:Envelope>"
    )


def _parse_body_child(xml_text: str) -> ET.Element:
    root = ET.fromstring(xml_text)
    body = root.find(f"{{{SOAP_NS}}}Body")
    assert body is not None
    return body[0]


def test_soap_inquiry_success(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:InquireWaterBillRequest>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "</aq:InquireWaterBillRequest>"
    )
    response = client.post(
        "/aquaco/soap",
        content=xml_req,
        headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": '"InquireWaterBill"',
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/xml")
    elem = _parse_body_child(response.text)
    assert elem.tag == f"{{{AQ_NS}}}InquireWaterBillResponse"
    assert elem.findtext(f"{{{AQ_NS}}}ResultCode") == "00"
    assert elem.findtext(f"{{{AQ_NS}}}AccountRef") == "WTR-440192"
    assert elem.findtext(f"{{{AQ_NS}}}OutstandingBalance") == "200.00"
    assert elem.findtext(f"{{{AQ_NS}}}CurrencyCode") == "EGP"


def test_soap_payment_success(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:PayWaterBillRequest>"
        "<aq:ExternalRef>PAY-2026-000010</aq:ExternalRef>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "<aq:PaidAmount>200.00</aq:PaidAmount>"
        "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
        "</aq:PayWaterBillRequest>"
    )
    response = client.post(
        "/aquaco/soap",
        content=xml_req,
        headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": '"PayWaterBill"',
        },
    )
    assert response.status_code == 200
    elem = _parse_body_child(response.text)
    assert elem.tag == f"{{{AQ_NS}}}PayWaterBillResponse"
    assert elem.findtext(f"{{{AQ_NS}}}ResultCode") == "00"
    assert elem.findtext(f"{{{AQ_NS}}}ExternalRef") == "PAY-2026-000010"
    assert elem.findtext(f"{{{AQ_NS}}}AquaReceiptNo") == "AQ-991044"
    assert elem.findtext(f"{{{AQ_NS}}}StatusText") == "SETTLED"


def test_soap_payment_overpay_by_amount(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:PayWaterBillRequest>"
        "<aq:ExternalRef>PAY-2026-000011</aq:ExternalRef>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "<aq:PaidAmount>250.00</aq:PaidAmount>"
        "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
        "</aq:PayWaterBillRequest>"
    )
    response = client.post(
        "/aquaco/soap",
        content=xml_req,
        headers={"SOAPAction": '"PayWaterBill"'},
    )
    assert response.status_code == 200
    elem = _parse_body_child(response.text)
    assert elem.findtext(f"{{{AQ_NS}}}ResultCode") == "AQ_ERR_OVERPAY"
    assert elem.findtext(f"{{{AQ_NS}}}FailureDetail") == (
        "Paid amount 250.00 EGP exceeds open bill balance 200.00 EGP"
    )


def test_soap_payment_forced_refusal_with_error_code_header(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:PayWaterBillRequest>"
        "<aq:ExternalRef>PAY-2026-000012</aq:ExternalRef>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "<aq:PaidAmount>150.00</aq:PaidAmount>"
        "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
        "</aq:PayWaterBillRequest>"
    )
    response = client.post(
        "/aquaco/soap",
        content=xml_req,
        headers={
            "SOAPAction": '"PayWaterBill"',
            "X-Mock-Outcome": "REFUSE",
            "X-Mock-Error-Code": "AQ_ERR_ACCOUNT_SUSPENDED",
        },
    )
    assert response.status_code == 200
    elem = _parse_body_child(response.text)
    assert elem.findtext(f"{{{AQ_NS}}}ResultCode") == "AQ_ERR_ACCOUNT_SUSPENDED"


def test_soap_payment_fail_magic_account(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:PayWaterBillRequest>"
        "<aq:ExternalRef>PAY-2026-000013</aq:ExternalRef>"
        "<aq:AccountRef>AQ-FAIL-001</aq:AccountRef>"
        "<aq:PaidAmount>100.00</aq:PaidAmount>"
        "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
        "</aq:PayWaterBillRequest>"
    )
    response = client.post(
        "/aquaco/soap",
        content=xml_req,
        headers={"SOAPAction": '"PayWaterBill"'},
    )
    assert response.status_code == 200
    elem = _parse_body_child(response.text)
    assert elem.findtext(f"{{{AQ_NS}}}ResultCode") == "AQ_ERR_OVERPAY"


def test_soap_payment_duplicate_external_ref_returns_stored_result(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:PayWaterBillRequest>"
        "<aq:ExternalRef>PAY-2026-000014</aq:ExternalRef>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "<aq:PaidAmount>180.00</aq:PaidAmount>"
        "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
        "</aq:PayWaterBillRequest>"
    )
    first = client.post("/aquaco/soap", content=xml_req, headers={"SOAPAction": '"PayWaterBill"'})
    second = client.post("/aquaco/soap", content=xml_req, headers={"SOAPAction": '"PayWaterBill"'})
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.text == first.text
    assert len(aquaco_store.PAYMENTS) == 1


def test_soap_query_found_and_not_found(client: TestClient) -> None:
    pay_req = _soap_envelope(
        "<aq:PayWaterBillRequest>"
        "<aq:ExternalRef>PAY-2026-000015</aq:ExternalRef>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "<aq:PaidAmount>200.00</aq:PaidAmount>"
        "<aq:CurrencyCode>EGP</aq:CurrencyCode>"
        "</aq:PayWaterBillRequest>"
    )
    client.post("/aquaco/soap", content=pay_req, headers={"SOAPAction": '"PayWaterBill"'})

    found_req = _soap_envelope(
        "<aq:QueryWaterPaymentRequest>"
        "<aq:ExternalRef>PAY-2026-000015</aq:ExternalRef>"
        "</aq:QueryWaterPaymentRequest>"
    )
    found_res = client.post(
        "/aquaco/soap",
        content=found_req,
        headers={"SOAPAction": '"QueryWaterPayment"'},
    )
    assert found_res.status_code == 200
    found_elem = _parse_body_child(found_res.text)
    assert found_elem.tag == f"{{{AQ_NS}}}PayWaterBillResponse"
    assert found_elem.findtext(f"{{{AQ_NS}}}ResultCode") == "00"
    assert found_elem.findtext(f"{{{AQ_NS}}}AquaReceiptNo") == "AQ-991044"

    missing_req = _soap_envelope(
        "<aq:QueryWaterPaymentRequest>"
        "<aq:ExternalRef>PAY-2026-999999</aq:ExternalRef>"
        "</aq:QueryWaterPaymentRequest>"
    )
    missing_res = client.post(
        "/aquaco/soap",
        content=missing_req,
        headers={"SOAPAction": '"QueryWaterPayment"'},
    )
    assert missing_res.status_code == 200
    missing_elem = _parse_body_child(missing_res.text)
    assert missing_elem.findtext(f"{{{AQ_NS}}}ResultCode") == "AQ_ERR_NOT_FOUND"


def test_soap_unknown_action_returns_400_fault(client: TestClient) -> None:
    xml_req = _soap_envelope(
        "<aq:InquireWaterBillRequest>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "</aq:InquireWaterBillRequest>"
    )
    response = client.post(
        "/aquaco/soap",
        content=xml_req,
        headers={"SOAPAction": '"CancelWaterBill"'},
    )
    assert response.status_code == 400
    elem = _parse_body_child(response.text)
    assert elem.tag == f"{{{SOAP_NS}}}Fault"


def test_soap_malformed_xml_returns_400_fault(client: TestClient) -> None:
    response = client.post(
        "/aquaco/soap",
        content="<soap:Envelope><soap:Body><unclosed></soap:Body>",
        headers={"SOAPAction": '"InquireWaterBill"'},
    )
    assert response.status_code == 400
    elem = _parse_body_child(response.text)
    assert elem.tag == f"{{{SOAP_NS}}}Fault"


def test_soap_doctype_rejected_with_400_fault(client: TestClient) -> None:
    doctype_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        f'<soap:Envelope xmlns:soap="{SOAP_NS}" xmlns:aq="{AQ_NS}">'
        "<soap:Body>"
        "<aq:InquireWaterBillRequest>"
        "<aq:AccountRef>WTR-440192</aq:AccountRef>"
        "</aq:InquireWaterBillRequest>"
        "</soap:Body></soap:Envelope>"
    )
    response = client.post(
        "/aquaco/soap",
        content=doctype_xml,
        headers={"SOAPAction": '"InquireWaterBill"'},
    )
    assert response.status_code == 400
    elem = _parse_body_child(response.text)
    assert elem.tag == f"{{{SOAP_NS}}}Fault"
