"""stdio MCP server against the mocked x402 endpoint. No live network."""
import ast
import asyncio
import json
import subprocess
import sys
import warnings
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
        "assert grounded_screen.__version__ == '0.3.0'\n"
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
    assert set(by_name) == {"grounded_extract", "grounded_screen"}
    extract = by_name["grounded_extract"]
    assert extract.description.startswith("Grounded Extract turns text into JSON for AI agents.")
    assert "0.005 USDC" in extract.description
    assert "40000" in extract.description
    props = extract.input_schema["properties"]
    assert "text" in props and "schema" in props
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


def test_unexpected_exception_returns_internal_error(env, monkeypatch):
    pytest.importorskip("mcp")

    class Boom:
        def extract(self, text, schema):
            raise RuntimeError("boom")

    monkeypatch.setattr("grounded_screen.mcp_server.ExtractClient", lambda: Boom())
    _, result = _call(_server(), "grounded_extract", {"text": INVOICE_TEXT, "schema": SCHEMA})
    body = _body(result)
    assert body["extracted"] is False
    assert body["reason"] == "internal_error"
    assert "boom" not in json.dumps(body)
    assert result.is_error is False
