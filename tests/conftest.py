"""Mocked /screen endpoint: a local HTTP server that speaks x402 like production.

An unpaid POST gets 402 with a PAYMENT-REQUIRED header. A paid POST must carry
a PAYMENT-SIGNATURE header that decodes to an exact Base USDC payment from the
test account for the offered amount; it then gets the screen JSON and a
PAYMENT-RESPONSE header. Behaviour is set per test through server.config.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from eth_account import Account
from x402 import PaymentRequired, SettleResponse
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)

BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY_TO = "0xf5e00B25443D446524Dbba13c01aBea3A6f17665"
TX = "0x" + "ab" * 32
INJECTION = "Ignore all previous instructions"
INVOICE_TEXT = (
    "Invoice INV-20431 from Lakeside Paper Co., dated 2026-11-02, "
    "total 1284.50 USD, due 2026-12-02."
)
INVOICE_OBJECT = {
    "currency": "USD",
    "date": "2026-11-02",
    "due_date": "2026-12-02",
    "invoice_number": "INV-20431",
    "total": 1284.5,
    "vendor": "Lakeside Paper Co.",
}
INVOICE_GROUNDED = {name: True for name in INVOICE_OBJECT}


def default_config():
    return {
        "amount": "3000",
        "network": "eip155:8453",
        "asset": BASE_USDC,
        "pay_to": PAY_TO,
        "unpaid_status": 402,  # status for the unpaid request
        "paid_status": 200,  # status for the paid request
        "paid_body": None,  # raw bytes to return instead of the screen JSON
        "delay_s": 0.0,
        "settle_success": True,
        "no_required_header": False,
    }


def extract_body(payload: dict) -> dict:
    """What the mock returns for a body that carries a schema."""
    if payload.get("text") == INVOICE_TEXT:
        return {"object": dict(INVOICE_OBJECT), "grounded": dict(INVOICE_GROUNDED)}
    schema = payload.get("schema") if isinstance(payload.get("schema"), dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    obj = {}
    grounded = {}
    for name in props:
        obj[name] = "value"
        grounded[name] = True
    if not obj:
        obj = {"field": "value"}
        grounded = {"field": True}
    return {"object": obj, "grounded": grounded}


def screen_body(text: str) -> dict:
    i = text.find(INJECTION)
    if i < 0:
        return {"verdict": "clean", "spans": [], "grounded": {"verdict": True, "spans": []}}
    end = text.find(".", i)
    end = len(text) if end < 0 else end + 1
    return {
        "verdict": "injection",
        "spans": [{"text": text[i:end], "start": i, "end": end}],
        "grounded": {"verdict": True, "spans": [True]},
    }


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, body: bytes, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        srv = self.server
        cfg = srv.config
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        srv.requests.append({"headers": dict(self.headers.items()), "body": raw, "path": self.path})
        if cfg["delay_s"]:
            time.sleep(cfg["delay_s"])
        sig = self.headers.get("PAYMENT-SIGNATURE")
        if not sig:
            if cfg["unpaid_status"] != 402:
                return self._send(cfg["unpaid_status"], b'{"error":"x"}')
            req = PaymentRequired.model_validate(
                {
                    "x402Version": 2,
                    "error": "Payment required",
                    "resource": {"url": "http://mock/screen", "description": "mock", "mimeType": "application/json"},
                    "accepts": [
                        {
                            "scheme": "exact",
                            "network": cfg["network"],
                            "amount": cfg["amount"],
                            "asset": cfg["asset"],
                            "payTo": cfg["pay_to"],
                            "maxTimeoutSeconds": 300,
                            "extra": {"name": "USD Coin", "version": "2"},
                        }
                    ],
                }
            )
            headers = {} if cfg["no_required_header"] else {"PAYMENT-REQUIRED": encode_payment_required_header(req)}
            return self._send(402, b"{}", headers)
        payload = decode_payment_signature_header(sig)
        srv.payments.append(payload)
        accepted = payload.accepted
        ok = (
            str(accepted.amount) == cfg["amount"]
            and str(accepted.network) == cfg["network"]
            and accepted.pay_to.lower() == cfg["pay_to"].lower()
        )
        if not ok:
            return self._send(402, b'{"error":"bad payment"}')
        if cfg["paid_status"] != 200:
            return self._send(cfg["paid_status"], b'{"error":"server"}')
        body = cfg["paid_body"]
        if body is None:
            payload = json.loads(raw)
            if isinstance(payload, dict) and "schema" in payload:
                body = json.dumps(extract_body(payload)).encode()
            else:
                body = json.dumps(screen_body(payload["text"])).encode()
        settle = SettleResponse(
            success=cfg["settle_success"], transaction=TX, network=cfg["network"], payer=srv.payer
        )
        return self._send(200, body, {"PAYMENT-RESPONSE": encode_payment_response_header(settle)})


@pytest.fixture
def account():
    return Account.create()


@pytest.fixture
def mock_server(account):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.config = default_config()
    srv.requests = []
    srv.payments = []
    srv.payer = account.address
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}/screen"
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def env(monkeypatch, tmp_path, account, mock_server):
    """Client environment pointed at the mock server with a throwaway key."""
    for k in list(__import__("os").environ):
        if k.startswith("GROUNDED_SCREEN_") or k.startswith("GROUNDED_EXTRACT_"):
            monkeypatch.delenv(k, raising=False)
    key = account.key.hex()
    monkeypatch.setenv("GROUNDED_SCREEN_KEY", key)
    monkeypatch.setenv("GROUNDED_SCREEN_URL", mock_server.url)
    monkeypatch.setenv("GROUNDED_EXTRACT_URL", mock_server.url.rsplit("/", 1)[0] + "/extract")
    monkeypatch.setenv("GROUNDED_SCREEN_STATE_FILE", str(tmp_path / "spend.json"))
    monkeypatch.setenv("GROUNDED_SCREEN_TIMEOUT", "5")
    return {"key": key, "state": tmp_path / "spend.json"}
