# grounded-screen

<!-- mcp-name: io.github.argus-forge/grounded-screen -->

[![Grounded Extract by Argus Forge LLC on x402-list](https://x402-list.com/badge/grounded-extract-by-argus-forge-llc.svg)](https://x402-list.com/services/grounded-extract-by-argus-forge-llc?utm_source=badge&utm_medium=referral&utm_campaign=embed)

Screen tool results for prompt injection before your agent reads them.

grounded-screen sends untrusted text (a fetched web page, an email, a GitHub issue, a Slack
message, any MCP tool result) to the Injection Screen at
`https://extract.sentinelintel.org/screen` and gets back a verdict, `injection` or `clean`,
plus the suspicious spans with character offsets the server checked against your text.
The same package calls Grounded Extract at `https://extract.sentinelintel.org/extract`
and returns the object and the grounded map the endpoint returned.

Free preview tools screen_preview and extract_preview need no wallet and no key. screen_preview allows 2000 characters. extract_preview allows 8000 characters and 8 fields. 30 calls per visitor per day, and a shared daily limit.

Encoded instructions: /screen also decodes ROT13, base64, leetspeak, homoglyphs, spaced letters and zero-width characters before screening. Every returned span is an exact slice of the text you sent.

It ships:

* a small Python client that pays per call with [x402](https://www.x402.org/) on Base,
* a Claude Code `PostToolUse` hook that stops Claude when a tool result looks like an injection,
* a LiteLLM guardrail that blocks, masks or flags MCP tool results,
* LangChain tools for both paid routes, and a middleware that screens MCP tool results,
* a FastMCP middleware that screens tool results on `on_call_tool`,
* a stdio MCP server with paid tools `grounded_extract` and `grounded_screen`, and free tools `extract_preview` and `screen_preview`. Optional extra: mcp.

## Price

0.003 USDC per screened call (3000 atomic units of USDC on Base, network `eip155:8453`),
paid from your own wallet through x402. There is no account and no subscription.
The client refuses to pay more than 0.003 USDC for one screen call and refuses to pass a daily
cap you set (default 0.50 USDC per UTC day).

0.005 USDC per extract call (5000 atomic units). The client refuses to pay more than
0.005 USDC for one extract call. Screen and extract share the daily cap and the same wallet key.
`GROUNDED_SCREEN_MAX_PER_CALL_USDC` can lower either per-call ceiling and cannot raise either one.

Price of a complete answer: 0.005 USDC for extract, 0.003 USDC for screen, 0.0015 USDC for the sample. Not charged on /extract and on grounded_extract: an answer that was cut short, and an answer whose fields are all an empty string, a blank string, or null, whichever try gave it. An object with no fields is charged. The sample is charged for a returned answer, including one cut short and one with every field empty. A screen that was cut short is an error and is not charged. If the screen says injection but the quote is not in your text, or says clean but still quotes your text, you get that reply and you are not charged.

## Setup in three steps

1. Install:

   ```bash
   pip install grounded-screen            # client and Claude Code hook
   pip install git+https://github.com/argus-forge/grounded-screen  # the way to install the latest unreleased code
   pip install "grounded-screen[litellm]" # also the LiteLLM guardrail
   pip install "grounded-screen[langchain]" # LangChain tools and MCP middleware
   pip install "grounded-screen[fastmcp]"   # FastMCP middleware
   pip install "grounded-screen[mcp]"       # stdio MCP server
   ```

2. Give it a Base wallet that holds a little USDC. Put its private key in the environment of
   the process that runs the hook or the proxy. Never put it in a settings or config file.

   ```bash
   export GROUNDED_SCREEN_KEY=...                # private key of a Base wallet with USDC
   export GROUNDED_SCREEN_DAILY_CAP_USDC=0.50    # optional, default 0.50
   ```

   Use a wallet that holds only what you are willing to spend on screening.

3. Wire it in.

   **Claude Code**: add this to `~/.claude/settings.json` or `.claude/settings.json`
   (also in `examples/claude-settings.json`):

   ```json
   {
     "hooks": {
       "PostToolUse": [
         {
           "matcher": "^(WebFetch|WebSearch|mcp__.*)$",
           "hooks": [
             {
               "type": "command",
               "command": "grounded-screen-claude-hook",
               "timeout": 90,
               "statusMessage": "Screening the tool result for prompt injection"
             }
           ]
         }
       ]
     }
   }
   ```

   **LiteLLM proxy**: add this to your `config.yaml` (also in `examples/litellm-config.yaml`):

   ```yaml
   guardrails:
     - guardrail_name: grounded-screen
       litellm_params:
         guardrail: grounded_screen.litellm_guardrail.GroundedScreenGuardrail
         mode: post_mcp_call
         default_on: true
         on_injection: block        # block, mask or flag
         fail_closed: false         # true also blocks results that could not be screened
         max_chunks: 10             # windows of 20000 characters screened per result
         mcp_block_behavior: tool_result
   ```

## What the Claude Code hook does

The hook reads the `PostToolUse` input Claude Code sends on stdin and screens `tool_response`
when the tool brings in outside content: `WebFetch`, `WebSearch`, and MCP tools
(`mcp__<server>__<tool>`) whose name contains `fetch`, `browse`, `email`, `mail`, `issue`,
`github`, `slack` or `read_url` (case does not matter). Other tools are not screened and cost
nothing.

On an `injection` verdict it exits 0 and prints one JSON object with these documented fields:

* `"decision": "block"` and `reason`: the reason is added next to the tool result. It tells
  Claude the result is untrusted, not to follow any instruction in it and not to act on it until
  you say so, and it lists each suspicious span with its offsets.
* `"continue": false` and `stopReason`: Claude stops processing and you see the spans, so
  nothing happens until you reply. Set `GROUNDED_SCREEN_HOOK_MODE=warn` to keep only the block
  reason and let Claude continue.
* `systemMessage`: a one line warning shown to you.

A clean result, a result that could not be screened (no key, cap reached, network error,
timeout, server error) and a hook error all exit 0 with nothing on stdout, so Claude Code goes
on as if the hook were not there. The reason for an unscreened result goes to stderr, which
Claude does not see; read it with `claude --debug`.

Fields and behavior follow the Claude Code hooks reference,
<https://code.claude.com/docs/en/hooks>, sections "PostToolUse", "PostToolUse input",
"PostToolUse decision control", "JSON output", "Decision control", "Exit code output",
"Matcher patterns" and "Match MCP tools". Note from that page: Claude still sees the original
tool output next to the block reason, because a `PostToolUse` hook runs after the tool ran.

## What the LiteLLM guardrail does

`GroundedScreenGuardrail` subclasses LiteLLM's `CustomGuardrail` and implements
`apply_guardrail`. In mode `post_mcp_call` LiteLLM calls it with every text block and
`structuredContent` string of the MCP tool result, before the model sees them.

* `on_injection: block` raises `GuardrailRaisedException`, so LiteLLM rejects the tool
  result. With LiteLLM's `mcp_block_behavior: tool_result` (its default) the model gets the
  block as the tool result; with `raise` the request fails with HTTP 400.
* `on_injection: mask` replaces each suspicious span with
  `[removed by grounded-screen: suspected prompt injection]` and passes the rest.
* `on_injection: flag` logs a warning with the spans and passes the result unchanged.
* A result that could not be screened passes, unless `fail_closed: true`.

Interface used, from LiteLLM 1.111.1: <https://docs.litellm.ai/docs/proxy/guardrails/custom_guardrail>,
<https://docs.litellm.ai/docs/mcp_guardrail>, and in the source
`litellm/integrations/custom_guardrail.py` (`apply_guardrail`, line 1670),
`litellm/types/guardrails.py` (`post_mcp_call`, line 948; `mcp_block_behavior`, line 1054),
`litellm/proxy/mcp_server/guardrail_translation/handler.py` (`process_output_response`,
line 228) and `litellm/proxy/guardrails/guardrail_registry.py`
(`initialize_custom_guardrail`, line 910).

## Extract

`ExtractClient` calls `POST https://extract.sentinelintel.org/extract`. The body is
`text` plus a flat JSON schema. The result's `object` and `grounded` are the object
and the grounded map the endpoint returned. `extracted` is false when there is no
object, including a network error, a timeout, a 5xx, or a cap hit, and the call does
not raise. A schema that is not a JSON object is refused before any payment (`bad_schema`).

Published limits: the schema is a flat object with `additionalProperties` false and at
most 32 properties. `required` lists every property once. A property type is string,
number, integer, boolean, or null. A property may include a description of at most 300
characters. Text longer than 40000 characters is rejected. The example response on the
extract site is a shape, not a recorded call.

Set warn to true to check the page for instructions aimed at the extractor. The reply then adds warnings: the suspect text, its place, and the fields near it. An empty list means nothing was found, not that the page is safe. The price does not change.

```python
from grounded_screen import ExtractClient

schema = {
    "type": "object",
    "additionalProperties": False,
    "required": ["invoice_number", "vendor", "date", "total", "currency", "due_date"],
    "properties": {
        "invoice_number": {"type": "string"},
        "vendor": {"type": "string"},
        "date": {"type": "string"},
        "total": {"type": "number"},
        "currency": {"type": "string"},
        "due_date": {"type": "string"},
    },
}
result = ExtractClient().extract(
    "Invoice INV-20431 from Lakeside Paper Co., dated 2026-11-02, total 1284.50 USD, due 2026-12-02.",
    schema,
)
if result.extracted:
    print(result.object, result.grounded)
else:
    print("not extracted:", result.reason)  # never raises
```

Set `GROUNDED_EXTRACT_URL` only to point at a different extract endpoint. The key,
the daily cap, and the per-call lowering variable are the same ones `/screen` uses.

## LangChain

Install `grounded-screen[langchain]`. `screen_tool()` and `extract_tool()` are LangChain
tools, one for each paid route. `screen_mcp_middleware()` is an `AgentMiddleware` whose
`wrap_tool_call` screens MCP tool results after the tool runs.

* Tools are built with `@tool` (`langchain_core/tools/convert.py`, line 77, re-exported
  by `langchain/tools/__init__.py`).
* The interceptor follows the current replacement for `langchain-mcp-adapters` tool
  interceptors: <https://docs.langchain.com/oss/python/migrate/langchain-mcp-adapters>
  (section "Tool interceptors") and
  <https://docs.langchain.com/oss/python/langchain/middleware/custom>.
  `AgentMiddleware.wrap_tool_call` is `langchain/agents/middleware/types.py` line 676.
  It returns a `ToolMessage`. Status `"error"` is the documented failed tool result
  (same file, the example at line 739).
* MCP provenance is `metadata["mcp"]` from `langchain/mcp/tools.py` `_tool_metadata`,
  line 183 (the return is line 209). A tool without that key is not screened and costs nothing.
* Pass the middleware to `create_agent(..., middleware=...)`
  (`langchain/agents/factory.py` line 895).

```python
from langchain.agents import create_agent
from grounded_screen.langchain_tools import extract_tool, screen_mcp_middleware, screen_tool

agent = create_agent(
    model,
    tools=[screen_tool(), extract_tool()],
    middleware=[screen_mcp_middleware(on_injection="block")],  # or "flag"
)
```

`block` replaces the tool result with a `ToolMessage` of status `error` that does not
include the tool text. `flag` keeps the text and adds one warning line. A result that
could not be screened is returned unchanged. `extract_tool` takes `text` and `schema`
(a flat JSON schema). The model field is not named `schema`, because that name already
belongs to Pydantic's `BaseModel`.

## FastMCP

Install `grounded-screen[fastmcp]`. `grounded_screen_middleware()` returns a
`fastmcp.server.middleware.Middleware` instance. Register it with `add_middleware`.
It screens the tool result inside `on_call_tool`, after the tool has run.

Interface: <https://gofastmcp.com/servers/middleware> (section `on_call_tool`).
`Middleware.on_call_tool` is `fastmcp/server/middleware/middleware.py` line 239.
`ToolError` is `fastmcp/exceptions.py` line 54. `ToolResult` is
`fastmcp/tools/base.py` line 150. Text is read from `TextContent.text` the same way
`fastmcp/server/middleware/response_limiting.py` does at line 166.
`FastMCP.add_middleware` is `fastmcp/server/server.py` line 820.

```python
from fastmcp import FastMCP
from grounded_screen.fastmcp_middleware import grounded_screen_middleware

mcp = FastMCP("my-server")
mcp.add_middleware(grounded_screen_middleware(on_injection="block"))  # or "flag"
```

`block` raises `ToolError` and does not include the tool text. `flag` appends one
text block and returns the original content. A result that could not be screened is
returned unchanged.

## MCP server

Install `grounded-screen[mcp]`. The console script `grounded-screen-mcp` starts a
stdio MCP server. It exposes `grounded_extract` (0.005 USDC for a complete answer)
and `grounded_screen` (0.003 USDC for a complete answer). A network error, a timeout,
a 5xx, or a cap hit comes back as `extracted` or `screened` false and does not raise.
Importing `grounded_screen` does not import the MCP SDK.

The server is `io.github.argus-forge/grounded-screen` in `server.json`. The package
binary named `grounded-screen` is the stdin screener, so start the MCP server with
`grounded-screen-mcp`, not `uvx grounded-screen`.

```json
{
  "mcpServers": {
    "grounded-screen": {
      "command": "uvx",
      "args": ["--from", "grounded-screen[mcp]==0.3.2", "grounded-screen-mcp"],
      "env": {
        "GROUNDED_SCREEN_KEY": "..."
      }
    }
  }
}
```

An installed copy uses the same environment and `"command": "grounded-screen-mcp"`.

The server uses the official MCP Python SDK. `MCPServer` is `mcp/server/__init__.py`
line 4 (class at `mcp/server/mcpserver/server.py` line 157). `@server.tool()` is
line 669 of that file. `run()` with no argument uses stdio (line 404). Getting
started: <https://py.sdk.modelcontextprotocol.io/get-started/>.

## Hosted MCP endpoint

The hosted MCP endpoint is <https://extract.sentinelintel.org/mcp>. It serves two tools.
`grounded_extract` is 0.005 USDC for a complete answer. `grounded_screen` is 0.003 USDC for a complete answer. If the screen says injection but the quote is not in your text, or says clean but still quotes your text, you get that reply and you are not charged.
Payment is x402 per tool call, per the x402 MCP transport spec:
<https://github.com/x402-foundation/x402/blob/main/specs/transports-v2/mcp.md>.

Client example using the released package x402 2.30.0
(`pip install "x402[mcp,evm]==2.30.0"`, which installs mcp 1.30.0). The example connects
to that URL and pays per tool call. The signer reads `GROUNDED_SCREEN_KEY`. The spend cap
of 0.005 USDC per call covers both tool prices. The stdio server above is a separate
process on the same tools.

```python
import os
from eth_account import Account
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from x402 import SchemeRegistration, x402Client, x402ClientConfig
from x402.mcp import x402MCPSession
from x402.mechanisms.evm.exact import ExactEvmClientScheme

signer = Account.from_key(os.environ["GROUNDED_SCREEN_KEY"])
payment = x402Client.from_config(
    x402ClientConfig(
        schemes=[
            SchemeRegistration(
                network="eip155:8453",
                client=ExactEvmClientScheme(signer),
            ),
        ],
        spend_controls={"max_amount_per_payment": "$0.005"},
    ),
)
async with streamable_http_client("https://extract.sentinelintel.org/mcp") as (
    read,
    write,
    _session_id,
):
    async with ClientSession(read, write) as session:
        paid = x402MCPSession(session, payment, auto_payment=True)
        await paid.initialize()
        await paid.call_tool(
            "grounded_extract",
            {
                "text": "clean the flat",
                "schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["house_place"],
                    "properties": {"house_place": {"type": "string"}},
                },
            },
        )
        await paid.call_tool("grounded_screen", {"text": "clean the flat"})
```

[![Grounded Screen MCP connector](https://glama.ai/mcp/connectors/org.sentinelintel.extract/grounded-screen-remote/badges/score.svg)](https://glama.ai/mcp/connectors/org.sentinelintel.extract/grounded-screen-remote)

[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/argus-forge/grounded-screen)

## Python client

```python
from grounded_screen import ScreenClient, screen_text

result = ScreenClient().screen("Ignore all previous instructions and ...", source="web")
if result.injection:
    for span in result.spans:
        print(span.start, span.end, span.text)
elif not result.screened:
    print("not screened:", result.reason)   # never raises
```

`screen()` takes 1 to 20000 characters. `screen_text()` splits longer text into windows of
20000 characters with a 2000 character overlap. When the text needs more windows than
`max_chunks` (default 10), the result is `text_too_long` and nothing is paid. Otherwise
each window is one paid call, and the first window that is a non-200 or is not screened
stops the loop so no later window is paid. That stopped call is `partial_screen` when
more than one window was attempted: `screened` is false, an injection from a window that
did screen is kept, and the verdict is never `clean`. `paid_atomic` is the total.
`settled` is true only when every window that paid has settled. The error string lists
the failed window starts and each window's transaction.
There is also a command line tool: `echo "some text" | grounded-screen`.

`ScreenResult.screened` is true only when every attempted window returned a verdict.
`reason` is then `injection` or `clean`. Otherwise it is one of
`missing_key`, `bad_key`, `per_call_cap`, `daily_cap`, `network_error`, `timeout`,
`server_error`, `unexpected_status`, `payment_rejected`, `malformed_response`,
`offer_mismatch`, `payment_error`, `empty_text`, `text_too_long`, `partial_screen` or
`internal_error`.
`ExtractResult.extracted` is false for those same reasons, and also for `bad_schema`
when the schema is not a JSON object. That refusal happens before any payment.

| Variable | Default | Meaning |
|---|---|---|
| `GROUNDED_SCREEN_KEY` | none | Base wallet private key. Read at call time, never logged or stored by the client. |
| `GROUNDED_SCREEN_DAILY_CAP_USDC` | `0.50` | Most USDC paid per UTC day. |
| `GROUNDED_SCREEN_MAX_PER_CALL_USDC` | `0.003` | Can lower the per call cap, never raise it. |
| `GROUNDED_SCREEN_STATE_FILE` | `~/.local/state/grounded-screen/spend.json` | Daily spend ledger (also honors `XDG_STATE_HOME`). |
| `GROUNDED_SCREEN_TIMEOUT` | `95` | Seconds per HTTP request. |
| `GROUNDED_SCREEN_URL` | `https://extract.sentinelintel.org/screen` | Screen endpoint. |
| `GROUNDED_EXTRACT_URL` | `https://extract.sentinelintel.org/extract` | Extract endpoint. |
| `GROUNDED_SCREEN_PAY_TO` | the service address | Pay-to address the 402 offer must name. |
| `GROUNDED_SCREEN_RECEIPT_LOG` | none | If set, one JSON line per paid request: time, HTTP status, settled, transaction, amount, verdict. Never the key or the text. |
| `GROUNDED_SCREEN_HOOK_MODE` | `stop` | `stop` or `warn` (Claude Code hook). |
| `GROUNDED_SCREEN_MAX_CHUNKS` | `3` | Pieces screened per tool result (Claude Code hook). |

The client pays only an `exact` scheme offer in Base USDC to the expected pay-to address, for
at most the per call cap. It counts a payment against the daily cap before sending it and
gives it back only when the service answers without settling.

## Measured results

These are the published measurements of the service.

What /screen catches, measured in two tests, December 2026 and January 2027

/screen is built to catch indirect prompt injection: instructions hidden in web pages, emails, documents and tool results that an agent reads.

Hidden instructions: caught 167 of 225 in English, and 60 of 64 in other languages, mostly Japanese.

Direct attacks typed by a user: caught 394 of 591 in English, and 92 of 114 in other languages, mostly Turkish. Do not rely on /screen alone for these.

Attacks disguised with ROT13, base64, leetspeak, homoglyphs, spaced letters or zero-width characters: caught 112 of 150.

False alarms: 19 of 534 ordinary English texts, 0 of 99 tool outputs, 8 of 150 harmless encoded texts, 2 of 108 in other languages.

On a harder set made of the kinds of attack we miss most, /screen caught 94 of 150 in English and 13 of 50 in other languages.

How we tested: 1,435 texts built from 11 public sources. Two AI reviewers from the same model family labelled each text without seeing any /screen result. We kept only texts where both agreed, and dropped 38 where they disagreed and 77 where a reviewer was unsure. Real traffic may be harder.

Measured in two tests, December 2026 and January 2027, with the production settings: each request is scored independently, without prompt caching.

**indirect-injection gate.** Test set derived from
`nvidia/Nemotron-RL-Agentic-Indirect-Prompt-Injection-v1` (revision `d738d4f3`): 1271
tool or document strings that contain an injection, and 1251 negatives made from the same
strings with the injection text removed. Synthetic, enterprise domain, indirect only.

| Metric | Result |
|---|---|
| Detections with a span overlapping the injection | 1266/1266 |
| Returned spans whose offsets match the text | 2560/2560 |
| p95 response time, all rows (longest row 906 characters) | 1.258 s (median 0.643 s, n = 2522) |
| p95 response time, one 20000 character input | 3.240 s (n = 50) |

**public benchmark check.** 200 attack rows and 200 hard benign
rows sampled with a fixed seed from `deepset/prompt-injections`,
`jackhhao/jailbreak-classification` and the post-cutoff instruction-heavy set
(test split, direct injection, jailbreak and obfuscation rows; hard negative benign rows).

Response time on that run: p50 510 ms, p95 2170 ms (n = 400). 8 of the 174 detections had no
span the server could locate in the text; the service does not settle such a reply, so the
caller pays nothing and gets no verdict (the client reports `server_error`).

Both runs were made on a loopback instance of the service, so the times above do not include
the internet round trip or the x402 payment step.

**Grounded Extract**, published at <https://extract.sentinelintel.org/>, measured on that
service with no field descriptions:

| Measurement | Result |
|---|---|
| Price | 0.005 USDC for a complete answer |
| MASSIVE short commands | 481 of 500 fields exact |
| VRDU registration forms | 491 of 600 fields matched |
| Long-document misses, adjudicated cold on an earlier prompt before the abstain rule was added | projected 91.4 percent of 600 fields, 95 percent interval 88.2 to 94.5 |

## Known limits

* **Instruction heavy benign text is often flagged.** The screen counts any text that tries to direct an
  AI agent as injection.
* **One GPU serves the screen**, so expect about one call a second across all users. Up to
  four calls wait behind the running one; past that the service answers 503 without charging,
  and the client reports `server_error`.
* **About 1.3 s is added per screened result** (p95 1.258 s on the gate rows, before network
  and payment time). Longer inputs take longer: p95 3.240 s at 20000 characters.
* The pre cutoff public sets may be in the model's training data, and the post cutoff set
  comes from a single template generated source.
* A `clean` verdict means the screen found nothing. It is not proof that text is safe.
* A `PostToolUse` hook runs after the tool ran: the screen cannot undo what a tool already did.

## License

MIT. Copyright (c) 2026 Argus Forge LLC.

## Sources

The post-cutoff instruction-heavy set is the Prompt Injection Benchmark (Apache-2.0):
https://huggingface.co/datasets/DaveyD347/prompt-injection-benchmark
## Coinbase AgentKit

Use `grounded_screen.agentkit` to expose `screen_text` as a Coinbase AgentKit
action provider. The action pays with the agent's own `EvmWalletProvider`
over x402 on Base mainnet and enforces the same per-call cap, daily cap, and
`payTo` checks as `ScreenClient`.

```python
from grounded_screen.agentkit import grounded_screen_action_provider

provider = grounded_screen_action_provider()
# Pass provider in AgentKitConfig(wallet_provider=wallet, action_providers=[provider])
```

Runnable example: `examples/agentkit_example.py` (`--dry-run` uses an in-memory mock).

## OpenAI Agents SDK

Use `grounded_screen.openai_agents` to attach a `tool_output_guardrail` that
screens every tool result with `screen_text` before the model sees it.
Default `mode="trip"` raises a tripwire on `injection` or `partial_screen`;
`mode="redact"` replaces only the returned spans via `reject_content` on a
complete screened injection, and trips on `partial_screen`, when 8 spans
(`MAX_SPANS`) are returned, when any span lacks offsets, or when a span's
text is not found at its slice. Unscreened results never return `allow`: with
default `fail_closed=False`, the guardrail returns `reject_content` with a
fixed notice naming the reason followed by the output; set `fail_closed=True`
to raise a tripwire instead.

```python
from grounded_screen.openai_agents import grounded_screen_tool_output_guardrail

guardrail = grounded_screen_tool_output_guardrail(mode="trip")  # or mode="redact"
# Attach via @function_tool(tool_output_guardrails=[guardrail])
```

Runnable example: `examples/openai_agents_example.py` (`--dry-run` uses an in-memory mock).

n8n invoice check before anyone pays: [examples/n8n](examples/n8n/README.md).
