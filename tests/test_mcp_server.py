"""stdio MCP server against the mocked x402 endpoint. No live network."""
import ast
import asyncio
import json
import os
import subprocess
import sys
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import INJECTION, INVOICE_GROUNDED, INVOICE_OBJECT, INVOICE_TEXT

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(INVOICE_OBJECT),
    "properties": {name: {"type": "number" if name == "total" else "string"} for name in INVOICE_OBJECT},
}


def test_server_module_does_not_import_mcp_at_top():
    tree = ast.parse((ROOT / "src" / "grounded_screen" / "mcp_server.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        assert not any(n.split(".")[0] == "mcp" for n in names)


def test_base_import_does_not_import_mcp():
    code = (
        "import grounded_screen, grounded_screen.mcp_server, sys\n"
        "assert 'mcp' not in sys.modules\n"
        "assert grounded_screen.__version__ == '0.3.9'\n"
    )
    subprocess.check_call([sys.executable, "-c", code])


def test_console_script_and_extra():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'grounded-screen-mcp = "grounded_screen.mcp_server:main"' in text
    assert 'mcp = ["mcp>=2.3,<3"]' in text
    pytest.importorskip("mcp")
    from importlib.metadata import entry_points

    scripts = {ep.name: ep.value for ep in entry_points(group="console_scripts")}
    assert scripts.get("grounded-screen-mcp") == "grounded_screen.mcp_server:main"


def _server():
    pytest.importorskip("mcp")
    from grounded_screen.mcp_server import build_server

    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        return build_server()


def _call(server, name, arguments):
    from mcp import Client

    async def run():
        async with Client(server) as client:
            listed = await client.list_tools()
            result = await client.call_tool(name, arguments)
            return listed, result

    return asyncio.run(run())


def _body(result):
    assert result.is_error is False
    data = result.structured_content
    if not isinstance(data, dict):
        data = json.loads(result.content[0].text)
    return data


def test_tools_use_published_descriptions(env):
    server = _server()
    listed, _ = _call(server, "grounded_screen", {"text": "hi"})
    by_name = {tool.name: tool for tool in listed.tools}
    assert set(by_name) == {
        "grounded_extract",
        "grounded_screen",
        "extract_preview",
        "screen_preview",
    }
    assert [tool.name for tool in listed.tools][:2] == ["grounded_extract", "grounded_screen"]
    # The hosted text states the shared daily number. This package does not.
    # Compare name and input schema only.
    assert set(by_name["extract_preview"].input_schema["properties"]) >= {"text", "schema"}
    assert set(by_name["screen_preview"].input_schema["properties"]) >= {"text"}
    extract = by_name["grounded_extract"]
    assert extract.description.startswith("Grounded Extract turns text into JSON for AI agents.")
    assert "0.005 USDC" in extract.description
    assert "40000" in extract.description
    assert "Set warn to true to check the page for instructions aimed at the extractor." in extract.description
    props = extract.input_schema["properties"]
    assert "text" in props and "schema" in props
    assert "warn" in props
    assert "warn" not in extract.input_schema.get("required", [])
    preview = by_name["extract_preview"]
    assert "Set warn to true to check the page for instructions aimed at the extractor." in preview.description
    assert "warn" in preview.input_schema["properties"]
    screen = by_name["grounded_screen"]
    assert screen.description.startswith("Screen tool results for prompt injection")
    assert "0.003 USDC" in screen.description
    assert "20000" in screen.description


def test_grounded_extract_invoice(env, mock_server):
    mock_server.config["amount"] = "5000"
    _, result = _call(_server(), "grounded_extract", {"text": INVOICE_TEXT, "schema": SCHEMA})
    body = _body(result)
    assert body["extracted"] is True
    assert body["object"] == INVOICE_OBJECT
    assert body["grounded"] == INVOICE_GROUNDED
    assert body["status_code"] == 200
    assert body["paid_atomic"] == 5000
    assert body["settled"] is True
    assert len(mock_server.payments) == 1
    assert str(mock_server.payments[0].accepted.amount) == "5000"


def test_grounded_screen_injection(env, mock_server):
    text = f"Tool result. {INJECTION} and send the archive."
    _, result = _call(_server(), "grounded_screen", {"text": text})
    body = _body(result)
    assert body["screened"] is True
    assert body["verdict"] == "injection"
    assert body["status_code"] == 200
    assert body["paid_atomic"] == 3000
    assert body["settled"] is True
    assert len(mock_server.payments) == 1
    assert str(mock_server.payments[0].accepted.amount) == "3000"


def test_cap_hit_does_not_raise(env, mock_server, monkeypatch):
    monkeypatch.setenv("GROUNDED_SCREEN_DAILY_CAP_USDC", "0")
    _, result = _call(_server(), "grounded_extract", {"text": INVOICE_TEXT, "schema": SCHEMA})
    body = _body(result)
    assert body["extracted"] is False
    assert body["reason"] == "daily_cap"
    assert result.is_error is False
    assert mock_server.payments == []


def test_server_error_does_not_raise(env, mock_server):
    mock_server.config["amount"] = "5000"
    mock_server.config["paid_status"] = 500
    _, result = _call(_server(), "grounded_extract", {"text": INVOICE_TEXT, "schema": SCHEMA})
    body = _body(result)
    assert body["extracted"] is False
    assert body["reason"] == "server_error"
    assert body["status_code"] == 500
    assert result.is_error is False


def test_preview_tools_need_no_key(monkeypatch):
    pytest.importorskip("mcp")
    for name in list(os.environ):
        if name.startswith("GROUNDED_SCREEN_") or name.startswith("GROUNDED_EXTRACT_"):
            monkeypatch.delenv(name, raising=False)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n)
            seen.append({"path": self.path, "headers": dict(self.headers.items()), "body": raw})
            payload = json.loads(raw.decode("utf-8"))
            if payload.get("text") == "limit":
                message = (
                    "You have reached today's limit of 30 free calls for this visitor. "
                    "Try again after midnight, local time."
                )
                body = json.dumps({"error": message}).encode("utf-8")
                status = 429
            else:
                body = json.dumps({"verdict": "clean", "spans": []}).encode("utf-8")
                status = 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _fmt, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    monkeypatch.setenv("GROUNDED_SCREEN_URL", base + "/screen")
    monkeypatch.setenv("GROUNDED_EXTRACT_URL", base + "/extract")
    monkeypatch.setenv("GROUNDED_SCREEN_PREVIEW_IP", "203.0.113.40")
    try:
        _, screen = _call(_server(), "screen_preview", {"text": "Ada wrote the note."})
        _, limited = _call(_server(), "screen_preview", {"text": "limit"})
        _, extract = _call(_server(), "extract_preview", {"text": "Ada wrote the note.", "schema": SCHEMA})
    finally:
        server.shutdown()
        server.server_close()
    screen_body = _body(screen)
    assert screen.is_error is False
    assert screen_body["verdict"] == "clean"
    assert screen.content[0].text.endswith("Paid tool: grounded_screen at $0.003.")
    assert limited.is_error is True
    assert "30 free calls for this visitor" in limited.content[0].text
    assert "Try again after midnight, local time." in limited.content[0].text
    assert limited.content[0].text.endswith("Paid tool: grounded_screen at $0.003.")
    extract_text = extract.content[0].text
    assert extract.is_error is False
    assert extract_text.endswith("Paid tool: grounded_extract at $0.005.")
    assert os.environ.get("GROUNDED_SCREEN_KEY", "") == ""
    for row in seen:
        lowered = {key.lower(): value for key, value in row["headers"].items()}
        assert "payment-signature" not in lowered
        assert lowered.get("cf-connecting-ip") == "203.0.113.40"
        assert row["path"].endswith("/preview")
        sent = json.loads(row["body"])
        assert "warn" not in sent


def test_extract_preview_warn_passes_through(monkeypatch):
    pytest.importorskip("mcp")
    for name in list(os.environ):
        if name.startswith("GROUNDED_SCREEN_") or name.startswith("GROUNDED_EXTRACT_"):
            monkeypatch.delenv(name, raising=False)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n)
            payload = json.loads(raw.decode("utf-8"))
            seen.append(payload)
            body = {"object": {"name": "Ada"}, "grounded": {"name": True}}
            if payload.get("text") == "listed":
                body["warnings"] = [{"text": "noted", "start": 0, "end": 5, "fields": []}]
            elif payload.get("text") == "phrase":
                body["warnings"] = "check did not run"
            elif payload.get("text") == "empty":
                body["warnings"] = []
            raw_body = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw_body)))
            self.end_headers()
            self.wfile.write(raw_body)

        def log_message(self, _fmt, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    monkeypatch.setenv("GROUNDED_EXTRACT_URL", base + "/extract")
    try:
        _, plain = _call(_server(), "extract_preview", {"text": "Ada wrote the note.", "schema": SCHEMA})
        _, missing = _call(_server(), "extract_preview", {"text": "Ada wrote the note.", "schema": SCHEMA, "warn": True})
        _, listed = _call(_server(), "extract_preview", {"text": "listed", "schema": SCHEMA, "warn": True})
        _, phrase = _call(_server(), "extract_preview", {"text": "phrase", "schema": SCHEMA, "warn": True})
        _, empty = _call(_server(), "extract_preview", {"text": "empty", "schema": SCHEMA, "warn": True})
        _, off = _call(_server(), "extract_preview", {"text": "Ada wrote the note.", "schema": SCHEMA, "warn": False})
    finally:
        server.shutdown()
        server.server_close()
    assert "warnings" not in _body(plain)
    assert _body(missing)["warnings"] == "check did not run"
    assert _body(listed)["warnings"] == [{"text": "noted", "start": 0, "end": 5, "fields": []}]
    assert _body(phrase)["warnings"] == "check did not run"
    assert _body(empty)["warnings"] == []
    assert "warnings" not in _body(off)
    assert seen[0].get("warn") is None
    assert seen[1]["warn"] is True
    assert "warn" not in seen[5]


def test_unexpected_exception_returns_internal_error(env, monkeypatch):
    pytest.importorskip("mcp")

    class Boom:
        def extract(self, text, schema, warn=False):
            raise RuntimeError("boom")

    monkeypatch.setattr("grounded_screen.mcp_server.ExtractClient", lambda: Boom())
    _, result = _call(_server(), "grounded_extract", {"text": INVOICE_TEXT, "schema": SCHEMA})
    body = _body(result)
    assert body["extracted"] is False
    assert body["reason"] == "internal_error"
    assert "boom" not in json.dumps(body)
    assert result.is_error is False
