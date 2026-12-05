# Changelog

## 0.3.0

* stdio MCP server with tools grounded_extract and grounded_screen. grounded_extract calls the extract client. grounded_screen calls the screen client. A network error, a timeout, a 5xx, or a cap hit returns a result and does not raise. Console script grounded-screen-mcp. Optional extra: mcp. server.json names the server io.github.argus-forge/grounded-screen. This release does not publish that file to the MCP registry.

## 0.2.0

* Extract client for POST /extract. Price 0.005 USDC per call. Same key and the same daily cap as /screen. The per-call ceiling is 0.005 USDC and can be lowered, never raised. A network error, a timeout, a 5xx, or a cap hit returns an unextracted result and does not raise. The result carries the object and the grounded map as the endpoint returned them.
* LangChain tools for /screen and /extract, and a middleware that screens MCP tool results through wrap_tool_call. Optional extra: langchain.
* FastMCP middleware that screens tool results through on_call_tool. Optional extra: fastmcp.

## 0.1.0

* Python client for POST /screen, a Claude Code PostToolUse hook, and a LiteLLM guardrail.
