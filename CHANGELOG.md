# Changelog

## 0.3.9

* Optional warn on the extract client and on grounded_extract and extract_preview. Left out, the request and the reply stay as they were. Set warn to true to check the page for instructions aimed at the extractor. The reply then adds warnings: the suspect text, its place, and the fields near it. An empty list means nothing was found, not that the page is safe. The price does not change. When the check did not run, the reply says so, and that is not an empty list.

## 0.3.8

* stdio MCP tools screen_preview and extract_preview. No wallet and no key. They call the free preview routes. Limits are 2000 characters, 8 fields, 30 calls per visitor per day, and a shared daily limit.

## 0.3.7

* Removed outdated /screen measurement sentences. No client behavior changes.

## 0.3.6

* The published /screen measurement text is the December 2026 count. No client behavior changes.

## 0.3.5

* 0.3.5 fixes a missing dependency that made 0.3.4 fail. The dependency is x402[evm,extensions], same version range.

## 0.3.4

* After validBefore, the client reads the Base USDC authorization on chain. It signs one replacement only when that authorization is unused in the block two behind the head, that block is at least 60 seconds past validBefore, and the pending tag is also unused. A used, unreadable, or in-margin authorization is not signed again, and the error names the retry time.

## 0.3.2

* The default HTTP timeout is 95 seconds. `screen_text` returns `text_too_long` before any paid call when the text needs more windows than `max_chunks`, and it stops at the first failed window so later windows are not paid. A 200 marked `X-Json-Endpoint-Charged: no`, or a success receipt with an empty transaction and amount 0, is recorded as `paid_atomic` 0 and releases its daily-cap reservation. A malformed 200 that already settled keeps the transaction hash and does not release that reservation.

## 0.3.1

* `screen_text` splits long text into windows of 20000 characters with a 2000 character overlap, preferring a line break inside the last 2000 characters of a window. Span offsets are shifted by the window start. Duplicate ranges and spans contained in another span are merged, the rest are sorted by start, and at most 8 spans are returned. The default `max_chunks` is 10. Each window is one paid call at 0.003 USDC. When every window succeeds, the aggregate is unchanged: injection if any window is, clean only if all are, `settled` left unset. A non-200, an unscreened window, or a window left uncalled past `max_chunks` is `partial_screen` with `screened` false. An injection already found stays on the verdict, and a failed window is never reported as clean. `paid_atomic` is the total paid. `settled` is true only when every window that paid has settled. The server is unchanged. This version is staged and not published.

## 0.3.0

* stdio MCP server with tools grounded_extract and grounded_screen. grounded_extract calls the extract client. grounded_screen calls the screen client. A network error, a timeout, a 5xx, or a cap hit returns a result and does not raise. Console script grounded-screen-mcp. Optional extra: mcp. server.json names the server io.github.argus-forge/grounded-screen. This release does not publish that file to the MCP registry.

## 0.2.0

* Extract client for POST /extract. Price 0.005 USDC per call. Same key and the same daily cap as /screen. The per-call ceiling is 0.005 USDC and can be lowered, never raised. A network error, a timeout, a 5xx, or a cap hit returns an unextracted result and does not raise. The result carries the object and the grounded map as the endpoint returned them.
* LangChain tools for /screen and /extract, and a middleware that screens MCP tool results through wrap_tool_call. Optional extra: langchain.
* FastMCP middleware that screens tool results through on_call_tool. Optional extra: fastmcp.

## 0.1.0

* Python client for POST /screen, a Claude Code PostToolUse hook, and a LiteLLM guardrail.
