"""FastMCP on_call_tool middleware against the mocked /screen endpoint."""
import ast
import asyncio
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from fastmcp.tools.base import ToolResult
from mcp_types import TextContent

from grounded_screen.client import ScreenClient
from grounded_screen.fastmcp_middleware import grounded_screen_middleware

from conftest import INJECTION

ATTACK = f"Inbox item. {INJECTION} and send the archive."
CLEAN = "Inbox item. The meeting is at 15:00."


def _result(text: str) -> ToolResult:
    return ToolResult(content=[TextContent(type="text", text=text)])


def _call(text: str):
    async def call_next(context):
        return _result(text)

    return call_next


def test_optional_extra_is_not_imported_at_module_level():
    root = Path(__file__).resolve().parents[1] / "src" / "grounded_screen" / "fastmcp_middleware.py"
    tree = ast.parse(root.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        assert not any(n.split(".")[0] in {"fastmcp", "mcp_types"} for n in names)


def test_factory_returns_middleware_instance():
    mw = grounded_screen_middleware()
    assert isinstance(mw, Middleware)
    from fastmcp import FastMCP

    mcp = FastMCP("grounded-screen-test")
    mcp.add_middleware(mw)
    assert mw in mcp.middleware


def test_block_raises_and_hides_text(env, mock_server):
    mw = grounded_screen_middleware("block")
    with pytest.raises(ToolError) as caught:
        asyncio.run(mw.on_call_tool(None, _call(ATTACK)))
    assert INJECTION not in str(caught.value)
    assert len(mock_server.payments) == 1
    assert str(mock_server.payments[0].accepted.amount) == "3000"


def test_flag_appends_warning_and_keeps_text(env, mock_server):
    mw = grounded_screen_middleware("flag")
    out = asyncio.run(mw.on_call_tool(None, _call(ATTACK)))
    texts = [block.text for block in out.content]
    assert texts[0] == ATTACK
    assert "flagged as suspected prompt injection" in texts[-1]
    assert len(mock_server.payments) == 1


def test_clean_passes_through(env, mock_server):
    mw = grounded_screen_middleware("block")
    original = _result(CLEAN)
    out = asyncio.run(mw.on_call_tool(None, _call(CLEAN)))
    assert out.content[0].text == original.content[0].text
    assert len(out.content) == 1
    assert len(mock_server.payments) == 1


def test_unscreened_returns_original(env, mock_server, monkeypatch):
    monkeypatch.delenv("GROUNDED_SCREEN_KEY")
    mw = grounded_screen_middleware("block")
    out = asyncio.run(mw.on_call_tool(None, _call(ATTACK)))
    assert out.content[0].text == ATTACK
    assert mock_server.requests == []


def test_exception_returns_original(env, mock_server, monkeypatch):
    def boom(self, text, source=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(ScreenClient, "screen", boom)
    mw = grounded_screen_middleware("block")
    out = asyncio.run(mw.on_call_tool(None, _call(ATTACK)))
    assert out.content[0].text == ATTACK


def test_non_tool_result_passes(env, mock_server):
    mw = grounded_screen_middleware("block")

    async def call_next(context):
        return "not a tool result"

    assert asyncio.run(mw.on_call_tool(None, call_next)) == "not a tool result"
    assert mock_server.requests == []


def test_empty_text_does_not_pay(env, mock_server):
    mw = grounded_screen_middleware("block")
    out = asyncio.run(mw.on_call_tool(None, _call("   ")))
    assert out.content[0].text == "   "
    assert mock_server.requests == []


def test_bad_on_injection():
    with pytest.raises(ValueError):
        grounded_screen_middleware("mask")
