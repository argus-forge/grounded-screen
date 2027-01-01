"""Extract client against the mocked x402 endpoint. No live network."""
import json
import logging

import pytest

from grounded_screen import ExtractClient, ExtractResult
from grounded_screen.client import TransportError, TransportTimeout, per_call_cap_atomic

from conftest import INVOICE_GROUNDED, INVOICE_OBJECT, INVOICE_TEXT, TX

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(INVOICE_OBJECT),
    "properties": {name: {"type": "number" if name == "total" else "string"} for name in INVOICE_OBJECT},
}


def spend(env):
    try:
        data = json.loads(env["state"].read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if isinstance(value, int)}


def assert_no_key(env, *texts):
    key = env["key"]
    bare = key[2:] if key.startswith("0x") else key
    for t in texts:
        assert key not in t and bare not in t


def test_invoice_returns_endpoint_object(env, mock_server, account, caplog):
    caplog.set_level(logging.DEBUG)
    mock_server.config["amount"] = "5000"
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert isinstance(r, ExtractResult)
    assert r.extracted and r.reason == "extracted"
    assert r.object == INVOICE_OBJECT and r.grounded == INVOICE_GROUNDED
    assert r.to_dict()["object"] == INVOICE_OBJECT
    assert r.paid_atomic == 5000 and r.transaction == TX and r.settled is True
    assert r.status_code == 200
    assert len(mock_server.requests) == 2 and len(mock_server.payments) == 1
    assert str(mock_server.payments[0].accepted.amount) == "5000"
    assert mock_server.payments[0].payload["authorization"]["from"].lower() == account.address.lower()
    sent = json.loads(mock_server.requests[0]["body"])
    assert sent["text"] == INVOICE_TEXT and sent["schema"] == SCHEMA
    assert mock_server.requests[0]["path"] == "/extract"
    assert sum(spend(env).values()) == 5000
    assert_no_key(env, caplog.text, repr(r), repr(ExtractClient()), json.dumps(r.to_dict()))
    joined = "".join(req["body"].decode() + json.dumps(req["headers"]) for req in mock_server.requests)
    assert_no_key(env, joined)


def test_returns_object_exactly_as_sent(env, mock_server):
    mock_server.config["amount"] = "5000"
    body = {"object": {"note": "flat"}, "grounded": {"note": False}, "extra": "ignored"}
    mock_server.config["paid_body"] = json.dumps(body).encode()
    r = ExtractClient().extract("clean the flat", {"type": "object", "properties": {"note": {"type": "string"}}})
    assert r.extracted
    assert r.object == {"note": "flat"}
    assert r.grounded == {"note": False}


def test_screen_on_extract_client_does_not_pay(env, mock_server):
    r = ExtractClient().screen(INVOICE_TEXT)
    assert not r.screened and r.reason == "internal_error"
    assert mock_server.requests == []


def test_missing_key(env, mock_server, monkeypatch):
    monkeypatch.delenv("GROUNDED_SCREEN_KEY")
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "missing_key" and r.object is None
    assert mock_server.requests == []


def test_bad_key(env, mock_server, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("GROUNDED_SCREEN_KEY", "not-a-key")
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "bad_key"
    assert mock_server.requests == []
    assert "not-a-key" not in caplog.text and "not-a-key" not in (r.error or "")


def test_bad_schema_does_not_pay(env, mock_server):
    r = ExtractClient().extract(INVOICE_TEXT, ["not", "a", "schema"])
    assert not r.extracted and r.reason == "bad_schema"
    assert mock_server.requests == [] and mock_server.payments == []


def test_empty_and_long_text(env, mock_server):
    assert ExtractClient().extract("  ", SCHEMA).reason == "empty_text"
    assert ExtractClient().extract("x" * 40001, SCHEMA).reason == "text_too_long"
    assert mock_server.requests == []


def test_per_call_ceiling_is_5000(env, monkeypatch):
    assert per_call_cap_atomic(ceiling=5000) == 5000
    monkeypatch.setenv("GROUNDED_SCREEN_MAX_PER_CALL_USDC", "1.00")
    assert per_call_cap_atomic(ceiling=5000) == 5000
    assert per_call_cap_atomic() == 3000
    monkeypatch.setenv("GROUNDED_SCREEN_MAX_PER_CALL_USDC", "0.004")
    assert per_call_cap_atomic(ceiling=5000) == 4000
    assert per_call_cap_atomic() == 3000


def test_offer_over_5000_refused(env, mock_server):
    mock_server.config["amount"] = "5001"
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "per_call_cap"
    assert mock_server.payments == [] and sum(spend(env).values()) == 0


def test_lowered_cap_blocks_extract_not_screen(env, mock_server, monkeypatch):
    from grounded_screen import ScreenClient

    monkeypatch.setenv("GROUNDED_SCREEN_MAX_PER_CALL_USDC", "0.004")
    mock_server.config["amount"] = "5000"
    refused = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert refused.reason == "per_call_cap" and mock_server.payments == []
    mock_server.config["amount"] = "3000"
    paid = ScreenClient().screen("Meeting notes only.")
    assert paid.screened and paid.paid_atomic == 3000
    assert len(mock_server.payments) == 1


def test_daily_cap_is_shared(env, mock_server, monkeypatch):
    from grounded_screen import ScreenClient

    monkeypatch.setenv("GROUNDED_SCREEN_DAILY_CAP_USDC", "0.008")
    mock_server.config["amount"] = "3000"
    assert ScreenClient().screen("Meeting notes only.").paid_atomic == 3000
    mock_server.config["amount"] = "5000"
    assert ExtractClient().extract(INVOICE_TEXT, SCHEMA).paid_atomic == 5000
    again = ExtractClient().extract(INVOICE_TEXT + " more", SCHEMA)
    assert not again.extracted and again.reason == "daily_cap"
    assert len(mock_server.payments) == 2
    assert sum(spend(env).values()) == 8000


def test_network_error(env, monkeypatch):
    monkeypatch.setenv("GROUNDED_EXTRACT_URL", "http://127.0.0.1:1/extract")
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "network_error" and r.object is None


def test_timeout(env, mock_server, monkeypatch):
    monkeypatch.setenv("GROUNDED_SCREEN_TIMEOUT", "0.3")
    mock_server.config["amount"] = "5000"
    mock_server.config["delay_s"] = 1.0
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "timeout"


def test_paid_timeout_keeps_spend(env):
    from x402 import PaymentRequired
    from x402.http.utils import encode_payment_required_header

    from conftest import BASE_USDC, PAY_TO
    from grounded_screen.client import HttpResponse

    req = PaymentRequired.model_validate(
        {
            "x402Version": 2,
            "resource": {"url": "http://mock/extract", "description": "m", "mimeType": "application/json"},
            "accepts": [
                {
                    "scheme": "exact",
                    "network": "eip155:8453",
                    "amount": "5000",
                    "asset": BASE_USDC,
                    "payTo": PAY_TO,
                    "maxTimeoutSeconds": 300,
                    "extra": {"name": "USD Coin", "version": "2"},
                }
            ],
        }
    )
    challenge = HttpResponse(402, {"PAYMENT-REQUIRED": encode_payment_required_header(req)}, b"{}")

    def post(url, body, headers, timeout):
        if "PAYMENT-SIGNATURE" in headers:
            raise TransportTimeout("t")
        return challenge

    r = ExtractClient(post=post).extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "timeout"
    assert sum(spend(env).values()) == 5000


def test_paid_network_error(env, mock_server):
    from grounded_screen.client import urllib_post

    mock_server.config["amount"] = "5000"

    def post(url, body, headers, timeout):
        if "PAYMENT-SIGNATURE" in headers:
            raise TransportError("network error: ConnectionResetError")
        return urllib_post(url, body, headers, timeout)

    r = ExtractClient(post=post).extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "network_error"


@pytest.mark.parametrize("status", [500, 502, 503])
def test_5xx_releases(env, mock_server, status):
    mock_server.config["amount"] = "5000"
    mock_server.config["paid_status"] = status
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "server_error" and r.status_code == status
    assert sum(spend(env).values()) == 0


def test_malformed_200(env, mock_server):
    mock_server.config["amount"] = "5000"
    mock_server.config["paid_body"] = b"not json"
    r = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "malformed_response"


def test_grounded_values_must_be_bool(env, mock_server):
    mock_server.config["amount"] = "5000"
    mock_server.config["paid_body"] = json.dumps(
        {"object": {"note": "flat"}, "grounded": {"note": "yes"}}
    ).encode()
    r = ExtractClient().extract("clean the flat", SCHEMA)
    assert not r.extracted and r.reason == "malformed_response"


def test_internal_error_never_raises(env):
    def post(url, body, headers, timeout):
        raise RuntimeError("boom")

    r = ExtractClient(post=post).extract(INVOICE_TEXT, SCHEMA)
    assert not r.extracted and r.reason == "internal_error"


def _sent(mock_server):
    return json.loads(mock_server.requests[0]["body"])


def test_warn_left_out_keeps_the_old_reply(env, mock_server):
    mock_server.config["amount"] = "5000"
    omitted = ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    assert "warn" not in _sent(mock_server)
    assert "warnings" not in omitted.to_dict()
    mock_server.requests.clear()
    off = ExtractClient().extract(INVOICE_TEXT, SCHEMA, warn=False)
    assert "warn" not in _sent(mock_server)
    assert "warnings" not in off.to_dict()
    assert set(off.to_dict()) == set(omitted.to_dict())


def test_warn_passes_the_service_warnings_through(env, mock_server):
    mock_server.config["amount"] = "5000"
    found = [{"text": "noted", "start": 1, "end": 2, "fields": ["vendor"]}]
    mock_server.config["paid_body"] = json.dumps(
        {"object": dict(INVOICE_OBJECT), "grounded": dict(INVOICE_GROUNDED), "warnings": found}
    ).encode()
    result = ExtractClient().extract(INVOICE_TEXT, SCHEMA, warn=True)
    assert _sent(mock_server)["warn"] is True
    assert result.to_dict()["warnings"] == found
    assert result.to_dict()["warnings"] is not found
    mock_server.requests.clear()
    mock_server.config["paid_body"] = json.dumps(
        {"object": dict(INVOICE_OBJECT), "grounded": dict(INVOICE_GROUNDED), "warnings": []}
    ).encode()
    empty = ExtractClient().extract(INVOICE_TEXT, SCHEMA, warn=True)
    assert empty.to_dict()["warnings"] == []
    mock_server.requests.clear()
    mock_server.config["paid_body"] = json.dumps(
        {
            "object": dict(INVOICE_OBJECT),
            "grounded": dict(INVOICE_GROUNDED),
            "warnings": "check did not run",
        }
    ).encode()
    phrase = ExtractClient().extract(INVOICE_TEXT, SCHEMA, warn=True)
    assert phrase.to_dict()["warnings"] == "check did not run"
    assert phrase.to_dict()["warnings"] != []


def test_warn_missing_field_is_not_an_empty_list(env, mock_server):
    mock_server.config["amount"] = "5000"
    mock_server.config["paid_body"] = json.dumps(
        {"object": dict(INVOICE_OBJECT), "grounded": dict(INVOICE_GROUNDED)}
    ).encode()
    result = ExtractClient().extract(INVOICE_TEXT, SCHEMA, warn=True)
    assert result.to_dict()["warnings"] == "check did not run"
    assert result.object == INVOICE_OBJECT


def test_receipt_log_has_no_object_or_text(env, mock_server, monkeypatch, tmp_path):
    mock_server.config["amount"] = "5000"
    log_path = tmp_path / "receipts.jsonl"
    monkeypatch.setenv("GROUNDED_SCREEN_RECEIPT_LOG", str(log_path))
    ExtractClient().extract(INVOICE_TEXT, SCHEMA)
    line = json.loads(log_path.read_text().splitlines()[0])
    assert line["http_status"] == 200 and line["settled"] is True
    assert line["verdict"] is None
    blob = json.dumps(line)
    assert "INV-20431" not in blob and "object" not in line
    assert_no_key(env, blob)
