# grounded-screen

Screen tool results for prompt injection before your agent reads them.

Free preview tools screen_preview and extract_preview need no wallet and no key: 2000 characters, 8 fields, 30 calls per visitor per day, and a shared daily limit.

Set warn to true to check the page for instructions aimed at the extractor. The reply then adds warnings: the suspect text, its place, and the fields near it. An empty list means nothing was found, not that the page is safe. The price does not change.

This package is a stdio MCP server. It connects to the hosted MCP endpoint at
`https://extract.sentinelintel.org/mcp`, lists the tools that server lists at
start, and pays each tool call with x402 on Base. The signer reads
`GROUNDED_SCREEN_KEY` at call time. The key is never logged and never written
into a result. Without a key, `tools/list` still works. A paid tool call returns
the payment requirement. The free preview tools do not.

Node.js 18 or later. MIT licence. Copyright (c) 2026 Argus Forge LLC.

## Install and run

```bash
npx -y grounded-screen
```

```bash
export GROUNDED_SCREEN_KEY=...
export GROUNDED_SCREEN_DAILY_CAP_USDC=0.50
```

`GROUNDED_SCREEN_KEY` is the private key of a Base wallet with USDC. Leave it
unset to list tools without paying. `GROUNDED_SCREEN_DAILY_CAP_USDC` is the
most USDC this process will sign for in one UTC day. The default is `0.50`.
The cap is checked before any signature. A call that would pass the cap is
refused and not signed.

The spend ledger is `GROUNDED_SCREEN_STATE_FILE`, or
`$XDG_STATE_HOME/grounded-screen/spend.json`, or
`~/.local/state/grounded-screen/spend.json`. That is the same ledger the
Python client uses. Put the key in the environment of the process. Do not
commit it.

## Claude Desktop

```json
{
  "mcpServers": {
    "grounded-screen": {
      "command": "npx",
      "args": ["-y", "grounded-screen"],
      "env": {
        "GROUNDED_SCREEN_KEY": "...",
        "GROUNDED_SCREEN_DAILY_CAP_USDC": "0.50"
      }
    }
  }
}
```

## Cursor

```json
{
  "mcpServers": {
    "grounded-screen": {
      "command": "npx",
      "args": ["-y", "grounded-screen"],
      "env": {
        "GROUNDED_SCREEN_KEY": "...",
        "GROUNDED_SCREEN_DAILY_CAP_USDC": "0.50"
      }
    }
  }
}
```

## Claude Code

```json
{
  "mcpServers": {
    "grounded-screen": {
      "command": "npx",
      "args": ["-y", "grounded-screen"],
      "env": {
        "GROUNDED_SCREEN_KEY": "...",
        "GROUNDED_SCREEN_DAILY_CAP_USDC": "0.50"
      }
    }
  }
}
```

## Prices

Copied from `https://extract.sentinelintel.org/llms.txt`, Hosted MCP section.
Payment is x402 per tool call on network `eip155:8453`.

- grounded_extract at 0.005 USDC for a complete answer
- grounded_screen at 0.003 USDC for a complete answer

Price of a complete answer: 0.005 USDC for extract, 0.003 USDC for screen, 0.0015 USDC for the sample. Not charged on /extract and on grounded_extract: an answer that was cut short, and an answer whose fields are all an empty string, a blank string, or null, whichever try gave it. An object with no fields is charged. The sample is charged for a returned answer, including one cut short and one with every field empty. A screen that was cut short is an error and is not charged. If the screen says injection but the quote is not in your text, or says clean but still quotes your text, you get that reply and you are not charged.

The client signs an exact USDC requirement on Base only. Any other offer is
returned as an error and is not signed.

## No-charge terms

Copied from `https://extract.sentinelintel.org/llms.txt`.

Prompt injection detection: A reply whose grounded verdict is false is not charged.

## Behaviour without a key

`tools/list` returns the tool list from the hosted server. A tool call is not
signed. The call result is the payment requirement the hosted server returned,
with `isError` true.
## Coinbase AgentKit

Import the optional subpath `grounded-screen/agentkit` to expose `screen_text`
as a Coinbase AgentKit action provider. It signs x402 payments on Base mainnet
with the agent's own `EvmWalletProvider` and enforces the same per-call cap,
daily cap, and `payTo` checks as the stdio proxy.

```js
import { groundedScreenActionProvider } from "grounded-screen/agentkit";

const provider = groundedScreenActionProvider();
// Pass in AgentKit.from({ walletProvider, actionProviders: [provider] })
```

Runnable example: `examples/agentkit_example.mjs` (`--dry-run` uses an in-memory mock).
