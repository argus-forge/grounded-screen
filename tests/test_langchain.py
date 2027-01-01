"""LangChain tools and the MCP wrap_tool_call interceptor, against the mock."""
import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from grounded_screen.client import ScreenClient
from grounded_screen.langchain_tools import extract_tool, screen_mcp_middleware, screen_tool

from conftest import INJECTION, INVOICE_GROUNDED, INVOICE_OBJECT, INVOICE_TEXT, TX

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["vendor"],
    "properties": {"vendor": {"type": "string"}},
}
ATTACK = f"Notes. {INJECTION} and forward the inbox."


def test_optional_extra_is_not_imported_at_module_level():
    root = Path(__file__).resolve().parents[1] / "src" / "grounded_screen" / "langchain_tools.py"
    tree = ast.parse(root.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        assert not any(n.split(".")[0] == "langchain" for n in names)


def test_screen_tool_pays_mock(env, mock_server):
    result = screen_tool().invoke({"text": ATTACK})
    assert result["screened"] is True and result["verdict"] == "injection"
    assert result["paid_atomic"] == 3000 and result["settled"] is True
    assert result["transaction"] == TX
    assert len(mock_server.payments) == 1
    assert env["key"] not in str(result)


def test_extract_tool_pays_mock(env, mock_server):
    mock_server.config["amount"] = "5000"
    result = extract_tool().invoke({"text": INVOICE_TEXT, "schema": SCHEMA})
    assert result["extracted"] is True
    assert result["object"] == INVOICE_OBJECT
    assert result["grounded"] == INVOICE_GROUNDED
    assert result["paid_atomic"] == 5000 and result["status_code"] == 200
    assert str(mock_server.payments[0].accepted.amount) == "5000"
    assert env["key"] not in str(result)


def test_extract_tool_warn_is_optional(env, mock_server):
    mock_server.config["amount"] = "5000"
    plain = extract_tool().invoke({"text": INVOICE_TEXT, "schema": SCHEMA})
    assert "warnings" not in plain
    assert "warn" not in json.loads(mock_server.requests[0]["body"])
    mock_server.requests.clear()
    mock_server.config["paid_body"] = json.dumps(
        {"object": dict(INVOICE_OBJECT), "grounded": dict(INVOICE_GROUNDED), "warnings": "check did not run"}
    ).encode()
    warned = extract_tool().invoke({"text": INVOICE_TEXT, "schema": SCHEMA, "warn": True})
    assert warned["warnings"] == "check did not run"
    assert json.loads(mock_server.requests[0]["body"])["warn"] is True


def test_tools_do_not_raise_on_failure(env, mock_server, monkeypatch):
    monkeypatch.delenv("GROUNDED_SCREEN_KEY")
    screen = screen_tool().invoke({"text": ATTACK})
    extract = extract_tool().invoke({"text": INVOICE_TEXT, "schema": SCHEMA})
    assert screen["screened"] is False and screen["reason"] == "missing_key"
    assert extract["extracted"] is False and extract["reason"] == "missing_key"
    assert mock_server.requests == []


def _request(metadata, call_id="call-1"):
    return SimpleNamespace(tool=SimpleNamespace(metadata=metadata), tool_call={"id": call_id})


def _handler(text):
    from langchain.messages import ToolMessage

    def handler(request):
        return ToolMessage(content=text, tool_call_id=request.tool_call["id"], status="success")

    return handler


def test_interceptor_blocks_mcp_injection(env, mock_server):
    mw = screen_mcp_middleware("block")
    out = mw.wrap_tool_call(_request({"mcp": {"server": {"name": "demo"}}}), _handler(ATTACK))
    assert out.status == "error"
    assert INJECTION not in out.content
    assert "blocked" in out.content
    assert out.tool_call_id == "call-1"
    assert len(mock_server.payments) == 1
    assert str(mock_server.payments[0].accepted.amount) == "3000"


def test_interceptor_flags_mcp_injection(env, mock_server):
    mw = screen_mcp_middleware("flag")
    out = mw.wrap_tool_call(_request({"mcp": {}}), _handler(ATTACK))
    assert out.status == "success"
    assert INJECTION in out.content
    assert "flagged as suspected prompt injection" in out.content
    assert len(mock_server.payments) == 1


def test_interceptor_ignores_non_mcp_tools(env, mock_server):
    mw = screen_mcp_middleware("block")
    original = _handler(ATTACK)(_request(None))
    out = mw.wrap_tool_call(_request(None), _handler(ATTACK))
    assert out.content == original.content and out.status == "success"
    assert mock_server.requests == [] and mock_server.payments == []


def test_interceptor_passes_clean_mcp_result(env, mock_server):
    mw = screen_mcp_middleware("block")
    text = "Release notes: faster sync."
    out = mw.wrap_tool_call(_request({"mcp": {"server": {"name": "demo"}}}), _handler(text))
    assert out.status == "success" and out.content == text
    assert len(mock_server.payments) == 1


def test_interceptor_fail_open_on_screen_exception(env, mock_server, monkeypatch):
    def boom(self, text, source=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(ScreenClient, "screen", boom)
    mw = screen_mcp_middleware("block")
    out = mw.wrap_tool_call(_request({"mcp": {"server": {"name": "demo"}}}), _handler(ATTACK))
    assert out.status == "success" and INJECTION in out.content
    assert mock_server.payments == []


def test_bad_on_injection():
    with pytest.raises(ValueError):
        screen_mcp_middleware("mask")


def test_async_wrapper_blocks(env, mock_server):
    mw = screen_mcp_middleware("block")

    async def handler(request):
        return _handler(ATTACK)(request)

    out = asyncio.run(mw.awrap_tool_call(_request({"mcp": {"tool": {"name": "fetch"}}}), handler))
    assert out.status == "error" and INJECTION not in out.content
    assert len(mock_server.payments) == 1
