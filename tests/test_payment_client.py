"""Client payment regressions for O2, O3, O4, the uncharged receipt, and O8.

Rank 2 and Rank 4 part B follow the payment audit. No live facilitator and no
paid call.
"""
from __future__ import annotations

import json

from x402 import PaymentRequired, SettleResponse
from x402.http.utils import encode_payment_required_header, encode_payment_response_header

from grounded_screen.client import (
    DEFAULT_TIMEOUT_S,
    HttpResponse,
    ScreenClient,
    SpendLedger,
    screen_text,
)

PAY_TO = "0x" + ("ab" * 20)
NETWORK = "eip155:8453"
ASSET = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
TX = "0x" + ("cd" * 32)


def _challenge(amount: str = "3000") -> HttpResponse:
    required = PaymentRequired.model_validate(
        {
            "x402Version": 2,
            "error": "Payment required",
            "resource": {"url": "http://mock/screen", "description": "mock", "mimeType": "application/json"},
            "accepts": [
                {
                    "scheme": "exact",
                    "network": NETWORK,
                    "amount": amount,
                    "asset": ASSET,
                    "payTo": PAY_TO,
                    "maxTimeoutSeconds": 300,
                    "extra": {"name": "USD Coin", "version": "2"},
                }
            ],
        }
    )
    return HttpResponse(402, {"PAYMENT-REQUIRED": encode_payment_required_header(required)}, b"{}")


def _paid(body: bytes, *, transaction: str, amount: str, success: bool = True, extra_headers=None) -> HttpResponse:
    settle = SettleResponse(success=success, transaction=transaction, network=NETWORK, amount=amount)
    headers = {"PAYMENT-RESPONSE": encode_payment_response_header(settle)}
    if extra_headers:
        headers.update(extra_headers)
    return HttpResponse(200, headers, body)


def _screen_body() -> bytes:
    return json.dumps(
        {
            "verdict": "injection",
            "spans": [],
            "grounded": {"verdict": False, "spans": []},
        }
    ).encode()


def test_o2_default_timeout_is_95_seconds():
    assert DEFAULT_TIMEOUT_S == 95.0


def test_rank2_windowed_client_rejects_oversize_and_stops_on_failure(tmp_path, monkeypatch):
    calls = []

    def fake_post(url, body, headers, timeout):
        calls.append((url, headers))
        return HttpResponse(status=502, headers={}, body=b'{"error":"router down"}')

    monkeypatch.setenv("GROUNDED_SCREEN_KEY", "0x" + ("22" * 32))
    monkeypatch.setenv("GROUNDED_SCREEN_STATE_FILE", str(tmp_path / "spend.json"))
    monkeypatch.setenv("GROUNDED_SCREEN_PAY_TO", PAY_TO)
    client = ScreenClient(post=fake_post)

    oversize = screen_text("a" * 250000, max_chunks=10, client=client)
    assert oversize.screened is False
    assert oversize.reason == "text_too_long"
    assert oversize.paid_atomic == 0
    assert len(calls) == 0

    three_windows = screen_text("b" * 50000, max_chunks=10, client=client)
    assert three_windows.screened is False
    assert len(calls) == 1


def test_rank4_uncharged_screen_releases_the_ledger(tmp_path, monkeypatch):
    state = tmp_path / "spend.json"
    monkeypatch.setenv("GROUNDED_SCREEN_KEY", "0x" + ("33" * 32))
    monkeypatch.setenv("GROUNDED_SCREEN_STATE_FILE", str(state))
    monkeypatch.setenv("GROUNDED_SCREEN_PAY_TO", PAY_TO)
    receipt = encode_payment_response_header(
        SettleResponse(success=True, transaction="", network=NETWORK, amount="0")
    )
    responses = [
        _challenge(),
        HttpResponse(
            status=200,
            headers={"X-Json-Endpoint-Charged": "no", "PAYMENT-RESPONSE": receipt},
            body=_screen_body(),
        ),
    ]
    client = ScreenClient(post=lambda _u, _b, _h, _t: responses.pop(0))
    result = client.screen("hello")
    assert result.screened is True
    assert result.paid_atomic == 0
    assert SpendLedger(state).spent_today() == 0


def test_rank4_empty_transaction_amount_zero_releases_without_the_header(tmp_path, monkeypatch):
    state = tmp_path / "spend.json"
    monkeypatch.setenv("GROUNDED_SCREEN_KEY", "0x" + ("44" * 32))
    monkeypatch.setenv("GROUNDED_SCREEN_STATE_FILE", str(state))
    monkeypatch.setenv("GROUNDED_SCREEN_PAY_TO", PAY_TO)
    responses = [
        _challenge(),
        _paid(_screen_body(), transaction="", amount="0"),
    ]
    client = ScreenClient(post=lambda _u, _b, _h, _t: responses.pop(0))
    result = client.screen("hello")
    assert result.screened is True
    assert result.paid_atomic == 0
    assert SpendLedger(state).spent_today() == 0


def test_o8_malformed_settled_body_keeps_the_transaction_and_the_reservation(tmp_path, monkeypatch):
    state = tmp_path / "spend.json"
    monkeypatch.setenv("GROUNDED_SCREEN_KEY", "0x" + ("55" * 32))
    monkeypatch.setenv("GROUNDED_SCREEN_STATE_FILE", str(state))
    monkeypatch.setenv("GROUNDED_SCREEN_PAY_TO", PAY_TO)
    responses = [
        _challenge(),
        _paid(b"not-json", transaction=TX, amount="3000"),
    ]
    client = ScreenClient(post=lambda _u, _b, _h, _t: responses.pop(0))
    result = client.screen("hello")
    assert result.screened is False
    assert result.reason == "malformed_response"
    assert result.transaction == TX
    assert result.paid_atomic == 3000
    assert SpendLedger(state).spent_today() == 3000
