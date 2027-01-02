"""stdio MCP server with the paid tools and two free preview tools.

Importing this module does not import the MCP SDK. build_server() and main()
do. The console script grounded-screen-mcp calls main(), which calls
MCPServer.run() with no transport argument, so the transport is stdio.

Interfaces used, from the official MCP Python SDK (package mcp 2.3.0):

* https://py.sdk.modelcontextprotocol.io/get-started/ documents MCPServer,
  the @mcp.tool() decorator, and mcp.run() with stdio as the default.
* mcp/server/__init__.py line 4 re-exports MCPServer.
* mcp/server/mcpserver/server.py line 157 defines class MCPServer.
  __init__ name and description are lines 158-162. run() is line 404 and
  defaults transport to "stdio" (line 406). tool() is line 669. The
  decorator's description argument is line 673, and it overrides the
  docstring (tools/base.py from_function, line 85).
* A parameter named schema would shadow BaseModel.schema. The SDK renames
  the field and keeps the public name as an alias
  (mcp/server/mcpserver/utilities/func_metadata.py lines 342-348) and passes
  that alias into the function (model_dump_one_level, lines 105-109).
* Unit tests connect in-process with mcp.client.client.Client, whose
  docstring at line 267 accepts an MCPServer. A live stdio launch uses
  mcp.client.stdio.StdioServerParameters (stdio.py line 94), which Client
  also accepts (client.py lines 270-272).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .client import (
    CHECK_NOT_RUN,
    DEFAULT_EXTRACT_URL,
    DEFAULT_TIMEOUT_S,
    DEFAULT_URL,
    EXTRACT_URL_ENV,
    TIMEOUT_ENV,
    URL_ENV,
    USER_AGENT,
    ExtractClient,
    screen_text,
)

WARN_TEXT = (
    "Set warn to true to check the page for instructions aimed at the extractor. "
    "The reply then adds warnings: the suspect text, its place, and the fields near it. "
    "An empty list means nothing was found, not that the page is safe. "
    "The price does not change."
)

PREVIEW_IP_ENV = "GROUNDED_SCREEN_PREVIEW_IP"
EXTRACT_PREVIEW_DESCRIPTION = (
    "Free preview of grounded_extract. No wallet and no API key. "
    "Send text of at most 8000 characters and a flat JSON schema with at most 8 properties. "
    "The reply is the filled object and a grounded map. "
    "Limits: 8000 characters, 8 fields, 30 calls per visitor per day, and a shared daily limit. "
    "A paid call is served first. "
    "The paid tool is grounded_extract at 0.005 USDC. "
    + WARN_TEXT
)
SCREEN_PREVIEW_DESCRIPTION = (
    "Free preview of grounded_screen. No wallet and no API key. "
    "Send text of at most 2000 characters. "
    "The reply is a verdict, injection or clean, and the suspicious spans. "
    "Limits: 2000 characters, 8 fields, 30 calls per visitor per day, and a shared daily limit. "
    "A paid call is served first. "
    "The paid tool is grounded_screen at 0.003 USDC."
)


def _paid_line(kind: str) -> str:
    if kind == "screen":
        return "Paid tool: grounded_screen at $0.003."
    return "Paid tool: grounded_extract at $0.005."


def _preview_url(kind: str) -> str:
    if kind == "screen":
        paid = os.environ.get(URL_ENV, "").strip() or DEFAULT_URL
    else:
        paid = os.environ.get(EXTRACT_URL_ENV, "").strip() or DEFAULT_EXTRACT_URL
    return paid.rstrip("/") + "/preview"


def _timeout() -> float:
    raw = os.environ.get(TIMEOUT_ENV, "").strip()
    if raw == "":
        return DEFAULT_TIMEOUT_S
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_S


def _post_preview(kind: str, payload: dict) -> tuple[int, dict]:
    """POST the preview route. No key is read and no payment header is sent."""
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    address = os.environ.get(PREVIEW_IP_ENV, "").strip()
    if address:
        headers["cf-connecting-ip"] = address
    request = urllib.request.Request(
        _preview_url(kind),
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    return status, parsed


def _preview_result(kind: str, status: int, payload: dict):
    from mcp_types import CallToolResult, TextContent

    line = _paid_line(kind)
    if status == 200:
        shown = json.dumps(payload, separators=(",", ":")) + "\n" + line
        return CallToolResult(
            content=[TextContent(type="text", text=shown)],
            structured_content=payload,
            is_error=False,
        )
    message = payload.get("error")
    if not isinstance(message, str) or message == "":
        message = "preview failed"
    return CallToolResult(
        content=[TextContent(type="text", text=message + "\n" + line)],
        structured_content={"error": message},
        is_error=True,
    )


def _preview_call(kind: str, payload: dict, *, asked: bool = False):
    try:
        status, parsed = _post_preview(kind, payload)
    except (urllib.error.URLError, TimeoutError, OSError):
        return _preview_result(kind, 0, {"error": "could not reach the preview"})
    if asked and status == 200 and isinstance(parsed, dict) and "warnings" not in parsed:
        parsed = dict(parsed)
        parsed["warnings"] = CHECK_NOT_RUN
    return _preview_result(kind, status, parsed)

# Published wording: https://extract.sentinelintel.org/ the opening paragraph,
# plus the schema limits on that page. Caps are the client ceilings.
EXTRACT_DESCRIPTION = (
    "Grounded Extract turns text into JSON for AI agents. Send any text plus a flat "
    "JSON schema and get back the filled object and a grounded map showing whether "
    "each value occurs in your text. Price of a complete answer: 0.005 USDC on Base, paid per "
    "request over x402, with no account or API key. The schema is a flat object with "
    "additionalProperties false and at most 32 properties. required lists every "
    "property once. A property type is string, number, integer, boolean, or null. "
    "A property may include a description of at most 300 characters. Text longer than "
    "40000 characters is rejected. The client refuses to pay more than 0.005 USDC for "
    "one call. Screen and extract share a daily cap, default 0.50 USDC. A network "
    "error, a timeout, a 5xx, or a cap hit returns extracted false and does not raise. "
    + WARN_TEXT
)

# Screen wording is the package's published description, plus the same caps.
SCREEN_DESCRIPTION = (
    "Screen tool results for prompt injection before your agent reads them. Send "
    "untrusted text and get back a verdict, injection or clean, plus the suspicious "
    "spans with character offsets. Price of a complete answer: 0.003 USDC on Base (3000 atomic "
    "units, network eip155:8453), paid per request over x402, with no account or API "
    "key. Text longer than 20000 characters is split into windows of 20000 characters "
    "with a 2000 character overlap. Each window is one paid call. The client refuses "
    "to pay more than 0.003 USDC for one call. Screen and extract share a daily cap, "
    "default 0.50 USDC. A network error, a timeout, a 5xx, or a cap hit returns "
    "screened false and does not raise."
)


def _internal(kind: str) -> dict:
    body = {
        "reason": "internal_error",
        "error": "internal error: Exception",
        "status_code": None,
        "paid_atomic": 0,
        "transaction": None,
        "settled": None,
        "latency_s": None,
    }
    if kind == "extract":
        body["extracted"] = False
        body["object"] = None
        body["grounded"] = None
    else:
        body["screened"] = False
        body["verdict"] = None
        body["spans"] = []
        body["grounded"] = None
    return body


def build_server():
    """Build an MCPServer. Imports mcp here, not at module import."""
    try:
        from mcp.server import MCPServer
    except ImportError as exc:  # pragma: no cover
        raise ImportError("Install the MCP extra: pip install 'grounded-screen[mcp]'") from exc

    from grounded_screen import __version__

    server = MCPServer(
        "grounded-screen",
        title="grounded-screen",
        description="Pay-per-call screen and grounded JSON extract for agents, over stdio.",
        version=__version__,
    )

    @server.tool(description=EXTRACT_DESCRIPTION)
    def grounded_extract(text: str, schema: dict, warn: bool = False) -> dict:
        """Extract a flat JSON object from text. One paid /extract call. Never raises."""
        try:
            return ExtractClient().extract(text, schema, warn=warn).to_dict()
        except Exception:
            failure = _internal("extract")
            failure["error"] = "internal error: Exception"
            return failure

    @server.tool(description=SCREEN_DESCRIPTION)
    def grounded_screen(text: str) -> dict:
        """Screen one text for prompt injection. One paid call per window. Never raises."""
        try:
            return screen_text(text, source="tool").to_dict()
        except Exception:
            return _internal("screen")

    @server.tool(description=EXTRACT_PREVIEW_DESCRIPTION)
    def extract_preview(text: str, schema: dict, warn: bool = False):
        """Free preview of grounded_extract. No key and no payment."""
        payload = {"text": text, "schema": schema}
        if warn is True:
            payload["warn"] = True
        return _preview_call("extract", payload, asked=warn is True)

    @server.tool(description=SCREEN_PREVIEW_DESCRIPTION)
    def screen_preview(text: str):
        """Free preview of grounded_screen. No key and no payment."""
        return _preview_call("screen", {"text": text})

    return server


def main() -> None:
    """Console script. Starts the stdio server and blocks. Import does not call this."""
    build_server().run()


if __name__ == "__main__":
    main()
