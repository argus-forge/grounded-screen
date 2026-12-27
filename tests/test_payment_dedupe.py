"""Offline payment-identifier dedupe. No live network and no paid call."""
import json
from datetime import datetime, timedelta, timezone

from x402 import PaymentRequired
from x402.http.utils import encode_payment_required_header

from grounded_screen import ExtractClient, ScreenClient
from grounded_screen.client import (
    PAYMENT_WINDOW_S,
    HttpResponse,
    TransportTimeout,
    request_key,
)

from conftest import BASE_USDC, PAY_TO
from test_client import spend

TEXT = "dedupe-marker-alpha-7f3c9a the ledger note"
OTHER = "dedupe-marker-beta-1c8e44 the other note"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["note"],
    "properties": {"note": {"type": "string"}},
}


def challenge(amount):
    req = PaymentRequired.model_validate(
        {
            "x402Version": 2,
            "resource": {"url": "http://mock/screen", "description": "m", "mimeType": "application/json"},
            "accepts": [
                {
                    "scheme": "exact",
                    "network": "eip155:8453",
                    "amount": amount,
                    "asset": BASE_USDC,
                    "payTo": PAY_TO,
                    "maxTimeoutSeconds": 300,
                    "extra": {"name": "USD Coin", "version": "2"},
                }
            ],
        }
    )
    return HttpResponse(402, {"PAYMENT-REQUIRED": encode_payment_required_header(req)}, b"{}")


def test_three_timeouts_sign_once_and_count_one_price(env):
    seen = []

    def post(url, body, headers, timeout):
        sig = headers.get("PAYMENT-SIGNATURE")
        if sig:
            seen.append(sig)
            raise TransportTimeout("t")
        return challenge("3000")

    client = ScreenClient(post=post)
    results = [client.screen(TEXT) for _ in range(3)]
    assert [r.screened for r in results] == [False, False, False]
    assert [r.reason for r in results] == ["timeout", "timeout", "timeout"]
    assert len(seen) == 3 and len(set(seen)) == 1
    assert sum(spend(env).values()) == 3000


def test_three_extract_timeouts_report_extracted_false(env):
    seen = []

    def post(url, body, headers, timeout):
        sig = headers.get("PAYMENT-SIGNATURE")
        if sig:
            seen.append(sig)
            raise TransportTimeout("t")
        return challenge("5000")

    client = ExtractClient(post=post)
    results = [client.extract(TEXT, SCHEMA) for _ in range(3)]
    assert [r.extracted for r in results] == [False, False, False]
    assert len(set(seen)) == 1
    assert sum(spend(env).values()) == 5000


def test_two_texts_sign_twice(env, mock_server):
    client = ScreenClient()
    assert client.screen(TEXT).screened
    assert client.screen(OTHER).screened
    assert len(mock_server.payments) == 2
    assert sum(spend(env).values()) == 6000


def test_after_the_window_a_repeat_signs_again(env, mock_server):
    current = {"at": datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)}

    def clock():
        return current["at"]

    client = ScreenClient(clock=clock)
    assert client.screen(TEXT).screened
    current["at"] = current["at"] + timedelta(seconds=PAYMENT_WINDOW_S + 1)
    assert client.screen(TEXT).screened
    assert len(mock_server.payments) == 2
    assert sum(spend(env).values()) == 6000


def test_server_without_extension_does_not_cause_a_second_signature(env, mock_server):
    client = ScreenClient()
    assert client.screen(TEXT).screened
    assert client.screen(TEXT).screened
    nonces = []
    for payload in mock_server.payments:
        inner = payload.payload if hasattr(payload, "payload") else {}
        auth = inner.get("authorization") if isinstance(inner, dict) else {}
        nonces.append((auth or {}).get("nonce"))
    assert len(nonces) == 2 and len(set(nonces)) == 1
    signed = []
    for item in mock_server.requests:
        for name, value in item["headers"].items():
            if name.lower() == "payment-signature":
                signed.append(value)
    assert len(signed) == 2 and len(set(signed)) == 1
    assert sum(spend(env).values()) == 3000


def test_state_file_holds_no_text_and_no_key(env, mock_server):
    ScreenClient().screen(TEXT)
    raw = env["state"].read_bytes()
    key = env["key"]
    bare = key[2:] if key.startswith("0x") else key
    assert TEXT.encode() not in raw
    assert key.encode() not in raw and bare.encode() not in raw
    data = json.loads(raw)
    record = data["payments"][request_key(mock_server.url, json.dumps({"text": TEXT}).encode())]
    assert record["header"] and record["id"].startswith("pay_")
    assert "text" not in record


def test_request_key_depends_on_url_and_body():
    assert request_key("http://a", b"one") != request_key("http://a", b"two")
    assert request_key("http://a", b"one") != request_key("http://b", b"one")
