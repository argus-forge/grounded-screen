import { AsyncLocalStorage } from "node:async_hooks";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { x402Client } from "@x402/core/client";
import { ExactEvmScheme } from "@x402/evm";
import { x402MCPClient } from "@x402/mcp";
import { privateKeyToAccount } from "viem/accounts";
import { SpendLedger, dailyCapAtomic, defaultStateFile } from "./ledger.js";
import { MAX_CHUNKS, mergeWindowResults, splitText } from "./windows.js";

export const DEFAULT_MCP_URL = "https://extract.sentinelintel.org/mcp";
export const KEY_ENV = "GROUNDED_SCREEN_KEY";
export const MCP_URL_ENV = "GROUNDED_SCREEN_MCP_URL";
const BASE_NETWORK = "eip155:8453";
const BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const PACKAGE_VERSION = "0.1.8";
const SCREEN_CEILING = 3000n;
const EXTRACT_CEILING = 5000n;
// payTo published in https://extract.sentinelintel.org/llms.txt
export const EXPECTED_PAY_TO = "0xf5e00B25443D446524Dbba13c01aBea3A6f17665";
export const PAY_TO_ENV = "GROUNDED_SCREEN_PAY_TO";
const callState = new AsyncLocalStorage();
const PREVIEW_TOOLS = new Set(["screen_preview", "extract_preview"]);
const EXTRACT_TOOLS = new Set(["grounded_extract", "extract_preview"]);
const PREVIEW_IP_ENV = "GROUNDED_SCREEN_PREVIEW_IP";
export const CHECK_NOT_RUN = "check did not run";

/**
 * Pass warnings through. Asked and missing is the service phrase, never an empty list.
 * Left out or false, the structured reply is unchanged.
 * @param {string} name
 * @param {Record<string, unknown> | null | undefined} args
 * @param {unknown} structured
 */
export function withWarnings(name, args, structured) {
  const asked = !!(args && args.warn === true);
  if (!asked || !EXTRACT_TOOLS.has(name)) return structured;
  if (structured == null || typeof structured !== "object" || Array.isArray(structured)) return structured;
  if (Object.prototype.hasOwnProperty.call(structured, "warnings")) return structured;
  if (structured.extracted === false || structured.error) return structured;
  return { ...structured, warnings: CHECK_NOT_RUN };
}

/**
 * Replace a secret with a fixed marker. Used before any text is written out.
 * @param {string} text
 * @param {string[]} secrets
 * @returns {string}
 */
export function redact(text, secrets) {
  let out = String(text ?? "");
  for (const secret of secrets) {
    if (!secret || secret.length < 8) continue;
    out = out.split(secret).join("[redacted]");
    const bare = secret.startsWith("0x") || secret.startsWith("0X") ? secret.slice(2) : "";
    if (bare.length >= 8) out = out.split(bare).join("[redacted]");
  }
  return out;
}

/**
 * Read GROUNDED_SCREEN_KEY. The returned raw strings are for redaction only.
 * @param {NodeJS.ProcessEnv} env
 * @returns {{ key: `0x${string}` | null, invalid: boolean, secrets: string[] }}
 */
export function readKey(env) {
  const raw = env[KEY_ENV];
  if (raw == null || String(raw).trim() === "") {
    return { key: null, invalid: false, secrets: [] };
  }
  const trimmed = String(raw).trim();
  const hex = trimmed.startsWith("0x") || trimmed.startsWith("0X") ? trimmed.slice(2) : trimmed;
  if (!/^[0-9a-fA-F]{64}$/.test(hex)) {
    return { key: null, invalid: true, secrets: [trimmed] };
  }
  const key = /** @type {`0x${string}`} */ ("0x" + hex);
  const secrets = trimmed === key ? [key] : [trimmed, key];
  return { key, invalid: false, secrets };
}

function errorResult(reason, error) {
  return {
    isError: true,
    content: [{ type: "text", text: JSON.stringify({ reason, error }) }],
  };
}

function formatUsdc(atomic) {
  const whole = atomic / 1_000_000n;
  const frac = (atomic % 1_000_000n).toString().padStart(6, "0").replace(/0+$/, "");
  return frac ? `${whole.toString()}.${frac}` : whole.toString();
}

function publicSettlement(response) {
  if (!response || typeof response !== "object") return undefined;
  const out = { success: response.success === true };
  if (typeof response.transaction === "string") out.transaction = response.transaction;
  if (typeof response.network === "string") out.network = response.network;
  return out;
}

export class GroundedProxy {
  /**
   * @param {{ url: string, env: NodeJS.ProcessEnv, ledger: SpendLedger, stderr?: (line: string) => void }} options
   */
  constructor(options) {
    this.url = options.url;
    this.env = options.env;
    this.ledger = options.ledger;
    this.stderr = options.stderr ?? (() => {});
    this.tools = [];
    this.client = null;
    this.paid = null;
    this.invalidKey = false;
    this.secrets = [];
    this.held = 0n;
    this.denyReason = "";
  }

  async connect() {
    const found = readKey(this.env);
    this.secrets = found.secrets;
    this.invalidKey = found.invalid;
    this.client = new Client({ name: "grounded-screen", version: PACKAGE_VERSION });
    const previewIp = String(this.env[PREVIEW_IP_ENV] ?? "").trim();
    const requestInit = previewIp ? { headers: { "cf-connecting-ip": previewIp } } : undefined;
    const transport = new StreamableHTTPClientTransport(new URL(this.url), { requestInit });
    await this.client.connect(transport);
    const listed = await this.client.listTools();
    this.tools = Array.isArray(listed.tools) ? listed.tools : [];
    this._bindPayer();
  }

  _bindPayer() {
    const found = readKey(this.env);
    this.secrets = found.secrets;
    this.invalidKey = found.invalid;
    if (!found.key) {
      this.paid = null;
      return;
    }
    const account = privateKeyToAccount(found.key);
    const payment = new x402Client().register(BASE_NETWORK, new ExactEvmScheme(account));
    this.paid = new x402MCPClient(this.client, payment, {
      autoPayment: true,
      onPaymentRequested: async (ctx) => this._approve(ctx),
    });
    this.paid.onAfterPayment((ctx) => this._after(ctx));
  }

  _acceptable(item) {
    if (!item || item.scheme !== "exact" || item.network !== BASE_NETWORK) return false;
    return String(item.asset ?? "").toLowerCase() === BASE_USDC;
  }

  _approve(ctx) {
    const local = callState.getStore();
    if (!local) return false;
    local.denyReason = "";
    const accepts = Array.isArray(ctx?.paymentRequired?.accepts) ? ctx.paymentRequired.accepts : [];
    const matching = accepts.filter((item) => this._acceptable(item));
    if (matching.length === 0) {
      local.denyReason = "offer_mismatch";
      return false;
    }
    const ceiling = ctx?.toolName === "grounded_extract" ? EXTRACT_CEILING : SCREEN_CEILING;
    const expected = String(this.env[PAY_TO_ENV] ?? "").trim().toLowerCase() || EXPECTED_PAY_TO.toLowerCase();
    const priced = [];
    let wrongPay = false;
    let overCeiling = false;
    for (const item of matching) {
      if (typeof item.amount !== "string" || !/^\d+$/.test(item.amount)) {
        local.denyReason = "offer_mismatch";
        return false;
      }
      const amount = BigInt(item.amount);
      const payTo = String(item.payTo ?? "").toLowerCase();
      if (payTo !== expected) {
        wrongPay = true;
        continue;
      }
      if (amount <= 0n || amount > ceiling) {
        overCeiling = true;
        continue;
      }
      priced.push(amount);
    }
    if (priced.length === 0) {
      local.denyReason = overCeiling ? "per_call_cap" : wrongPay ? "offer_mismatch" : "offer_mismatch";
      return false;
    }
    const max = priced.reduce((best, amount) => (amount > best ? amount : best), 0n);
    if (!this.ledger.reserve(max, dailyCapAtomic(this.env))) {
      local.denyReason = "daily_cap";
      return false;
    }
    local.held = max;
    return true;
  }

  _after(ctx) {
    const local = callState.getStore();
    if (!local) return;
    const actualRaw = ctx?.paymentPayload?.accepted?.amount;
    const actual = typeof actualRaw === "string" && /^\d+$/.test(actualRaw) ? BigInt(actualRaw) : local.held;
    const settle = ctx?.settleResponse;
    const held = local.held;
    local.held = 0n;
    const tx = typeof settle?.transaction === "string" ? settle.transaction.trim() : "";
    const uncharged = receiptUncharged(ctx);
    const charged = settle?.success === true && tx !== "" && !uncharged;
    if (!charged) {
      if (held > 0n) this.ledger.release(held);
      local.settlement = { success: false, transaction: "", amount: "0" };
      return;
    }
    if (actual < held) this.ledger.release(held - actual);
    local.settlement = { success: true, transaction: tx, amount: actual.toString() };
    this.stderr(`grounded-screen settled amount_usdc=${formatUsdc(actual)} transaction=${tx}`);
  }

  _releaseLocal(local) {
    if (local && local.held > 0n) {
      const held = local.held;
      local.held = 0n;
      this.ledger.release(held);
    }
  }

  /**
   * @param {string} name
   * @param {Record<string, unknown>} args
   */
  async call(name, args) {
    const text = args && typeof args.text === "string" ? args.text : null;
    if (name === "grounded_screen" && text != null && text.length > 20000) {
      return this._screenLong(args);
    }
    return this._callOnce(name, args);
  }

  /**
   * @param {string} name
   * @param {Record<string, unknown>} args
   */
  async _forward(name, args) {
    const result = await this.client.callTool({ name, arguments: args });
    const meta = result && result._meta ? result._meta["x402/payment-response"] : null;
    return {
      content: result.content,
      isError: result.isError,
      structuredContent: result.structuredContent,
      payment: meta && typeof meta === "object" ? meta : null,
    };
  }

  async _invoke(name, args) {
    if (PREVIEW_TOOLS.has(name)) {
      return this._forward(name, args);
    }
    if (this.invalidKey) {
      return { ...errorResult("bad_key", `${KEY_ENV} is not a valid private key`), payment: null };
    }
    if (!this.paid) {
      return this._forward(name, args);
    }
    const local = { held: 0n, denyReason: "", settlement: null };
    return callState.run(local, () => this._invokePaid(name, args, local));
  }

  /**
   * @param {string} name
   * @param {Record<string, unknown>} args
   * @param {{ held: bigint, denyReason: string, settlement: object | null }} local
   */
  async _invokePaid(name, args, local) {
    try {
      const result = await this.paid.callTool(name, args ?? {});
      this._releaseLocal(local);
      const recorded = local.settlement;
      local.settlement = null;
      return {
        content: result.content,
        isError: result.isError,
        structuredContent: result.structuredContent,
        payment: result.paymentResponse && typeof result.paymentResponse === "object" ? result.paymentResponse : null,
        recorded,
      };
    } catch (err) {
      const kept = keptSettlement(local, err);
      const message = redact(err && err.message ? err.message : "payment failed", this.secrets);
      if (kept) {
        local.settlement = kept;
        return {
          ...errorResult("malformed_response", message),
          payment: kept,
          recorded: kept,
        };
      }
      local.settlement = null;
      this._releaseLocal(local);
      if (message === "Payment request denied") {
        const reason = local.denyReason || "daily_cap";
        const error = reason === "daily_cap"
          ? "daily cap would be passed; not paying"
          : reason === "per_call_cap"
            ? "payment offer is over the per-call ceiling"
            : "payment offer was not an exact Base USDC requirement";
        return { ...errorResult(reason, error), payment: null };
      }
      return { ...errorResult("payment_error", message), payment: null };
    }
  }

  /**
   * The object a single tool call returns. Payment details stay off this object
   * unless this proxy is paying, and then only the public settlement fields.
   * @param {{ content: unknown, isError: boolean, structuredContent: unknown, payment: object | null }} full
   */
  _public(full) {
    if (!this.paid) {
      return {
        content: full.content,
        isError: full.isError,
        structuredContent: full.structuredContent,
      };
    }
    const settlement = publicSettlement(full.payment);
    return {
      content: full.content,
      isError: full.isError,
      structuredContent: full.structuredContent,
      ...(settlement ? { _meta: { "x402/payment-response": settlement } } : {}),
    };
  }

  /**
   * @param {string} name
   * @param {Record<string, unknown>} args
   */
  async _callOnce(name, args) {
    const out = this._public(await this._invoke(name, args));
    out.structuredContent = withWarnings(name, args, out.structuredContent);
    return out;
  }

  /**
   * One paid grounded_screen call per window, then the same merge as the Python client.
   * A failed or uncalled window is partial_screen and is never a full clean or injection.
   * @param {Record<string, unknown>} args
   */
  async _screenLong(args) {
    const pieces = splitText(String(args.text)).filter((piece) => piece.text.trim());
    if (pieces.length === 0) {
      return errorResult("empty_text", "text is empty");
    }
    if (pieces.length > MAX_CHUNKS) {
      const body = {
        screened: false,
        verdict: null,
        spans: [],
        reason: "text_too_long",
        error: `text needs ${pieces.length} windows, over the maximum of ${MAX_CHUNKS}`,
        paid_atomic: 0,
        settled: null,
      };
      return {
        isError: true,
        content: [{ type: "text", text: JSON.stringify(body) }],
        structuredContent: body,
      };
    }
    const hits = [];
    const attempted = [];
    const skipped = [];
    for (const piece of pieces) {
      const full = await this._invoke("grounded_screen", { ...args, text: piece.text });
      const payload = readScreenPayload(full);
      const payment = paymentOf(full.payment, full.recorded);
      const ok = !windowFailed(full, payload);
      attempted.push({ start: piece.start, ok, payload, payment, full });
      if (ok && payload.verdict === "injection") {
        hits.push({ start: piece.start, spans: spansOf(payload) });
      }
      if (!ok) break;
    }
    const failed = attempted.filter((row) => !row.ok);
    if (failed.length === 0 && skipped.length === 0) {
      if (hits.length > 0) {
        return screenToolResult(screenPayload("injection", mergeWindowResults(hits)));
      }
      return screenToolResult(screenPayload("clean", []));
    }
    if (attempted.length === 1 && skipped.length === 0) {
      return this._public(attempted[0].full);
    }
    return partialToolResult(pieces, attempted, skipped, hits);
  }
}

function receiptUncharged(ctx) {
  const bags = [ctx?.responseHeaders, ctx?.headers, ctx?.settleResponse?.headers];
  for (const bag of bags) {
    if (!bag || typeof bag !== "object") continue;
    for (const [key, value] of Object.entries(bag)) {
      if (String(key).toLowerCase() === "x-json-endpoint-charged" && String(value).trim().toLowerCase() === "no") {
        return true;
      }
    }
  }
  const settle = ctx?.settleResponse;
  if (!settle || settle.success !== true) return false;
  const tx = typeof settle.transaction === "string" ? settle.transaction.trim() : "";
  return tx === "" && String(settle.amount) === "0";
}

function keptSettlement(local, err) {
  const candidates = [err && err.settleResponse, local && local.settlement];
  for (const source of candidates) {
    if (!source || source.success !== true) continue;
    const tx = typeof source.transaction === "string" ? source.transaction.trim() : "";
    if (!tx) continue;
    const amount = source.amount != null ? source.amount : "";
    return { success: true, transaction: tx, amount: String(amount) };
  }
  return null;
}

function readScreenPayload(result) {
  if (!result || result.isError) return null;
  const structured = result.structuredContent;
  if (structured && (structured.verdict === "injection" || structured.verdict === "clean")) {
    return structured;
  }
  const text = result.content && result.content[0] ? result.content[0].text : "";
  if (typeof text !== "string") return null;
  try {
    const data = JSON.parse(text);
    if (data && (data.verdict === "injection" || data.verdict === "clean")) return data;
  } catch {
    return null;
  }
  return null;
}

function readStatus(once) {
  const structured = once && once.structuredContent;
  if (structured && Number.isInteger(structured.status_code)) return structured.status_code;
  const text = once && once.content && once.content[0] ? once.content[0].text : "";
  if (typeof text !== "string") return null;
  try {
    const data = JSON.parse(text);
    if (data && Number.isInteger(data.status_code)) return data.status_code;
  } catch {
    return null;
  }
  return null;
}

function windowFailed(once, payload) {
  if (!payload || (payload.verdict !== "injection" && payload.verdict !== "clean")) return true;
  if (once && once.isError) return true;
  const status = readStatus(once);
  return status != null && status !== 200;
}

function paymentOf(payment, recorded) {
  const source = payment && typeof payment === "object" ? payment : null;
  const noted = recorded && typeof recorded === "object" ? recorded : null;
  if (!source && !noted) return { paid: 0, tx: "", settled: null };
  const tx = typeof (source && source.transaction) === "string"
    ? source.transaction
    : typeof (noted && noted.transaction) === "string"
      ? noted.transaction
      : "";
  let settled = null;
  if (source && source.success === true) settled = true;
  else if (source && source.success === false) settled = false;
  else if (noted && noted.success === true) settled = true;
  else if (noted && noted.success === false) settled = false;
  let paid = 0;
  if (settled === true) {
    const amount = (source && source.amount != null) ? source.amount : noted && noted.amount;
    if (typeof amount === "string" && /^\d+$/.test(amount)) paid = Number(amount);
    else if (typeof amount === "bigint" && amount > 0n && amount <= BigInt(Number.MAX_SAFE_INTEGER)) {
      paid = Number(amount);
    }
  }
  return { paid, tx, settled };
}

function settledText(settled) {
  if (settled === true) return "true";
  if (settled === false) return "false";
  return "null";
}

function partialError(failedStarts, paid, settled, windows) {
  const starts = failedStarts.join(",");
  const list = windows.map((row) => `${row.start}:${row.tx || ""}`).join(",");
  return `partial_screen failed_starts=${starts} paid_atomic=${paid} settled=${settledText(settled)} windows=${list}`;
}

function partialToolResult(pieces, attempted, skipped, hits) {
  const merged = hits.length > 0 ? mergeWindowResults(hits) : [];
  const verdict = hits.length > 0 ? "injection" : null;
  const failedStarts = attempted.filter((row) => !row.ok).map((row) => row.start).concat(skipped);
  const byStart = new Map(attempted.map((row) => [row.start, row]));
  const windows = pieces.map((piece) => {
    const row = byStart.get(piece.start);
    return { start: piece.start, tx: row && row.payment.tx ? row.payment.tx : "" };
  });
  const paidRows = attempted.filter((row) => row.payment.paid > 0);
  const settled = paidRows.length === 0 ? null : paidRows.every((row) => row.payment.settled === true);
  const paid = attempted.reduce((sum, row) => sum + row.payment.paid, 0);
  const txs = attempted.map((row) => row.payment.tx).filter((tx) => tx);
  let status = null;
  for (const row of attempted) {
    if (!row.ok) {
      status = readStatus(row.full);
      break;
    }
  }
  const grounded = verdict === "injection" && merged.length > 0 ? true : null;
  const body = {
    screened: false,
    verdict,
    spans: merged.map((span) => ({
      text: span.text,
      start: span.start,
      end: span.end,
      grounded: Boolean(span.grounded),
    })),
    reason: "partial_screen",
    error: partialError(failedStarts, paid, settled, windows),
    status_code: status,
    paid_atomic: paid,
    transaction: txs.length > 0 ? txs.join(",") : null,
    settled,
    latency_s: null,
    grounded,
  };
  return {
    isError: true,
    content: [{ type: "text", text: JSON.stringify(body) }],
    structuredContent: body,
  };
}

function spansOf(payload) {
  const raw = Array.isArray(payload.spans) ? payload.spans : [];
  const flags = payload.grounded && Array.isArray(payload.grounded.spans) ? payload.grounded.spans : null;
  return raw.map((span, index) => ({
    text: typeof span.text === "string" ? span.text : "",
    start: Number.isInteger(span.start) ? span.start : null,
    end: Number.isInteger(span.end) ? span.end : null,
    grounded: flags && flags.length === raw.length ? Boolean(flags[index]) : Number.isInteger(span.start) && Number.isInteger(span.end),
  }));
}

function screenPayload(verdict, spans) {
  return {
    verdict,
    spans: spans.map((span) => ({ text: span.text, start: span.start, end: span.end })),
    grounded: {
      verdict: verdict === "clean" ? spans.length === 0 : spans.some((span) => span.grounded),
      spans: spans.map((span) => Boolean(span.grounded)),
    },
  };
}

function screenToolResult(payload) {
  return {
    isError: false,
    content: [{ type: "text", text: JSON.stringify(payload) }],
    structuredContent: payload,
  };
}

/**
 * @param {NodeJS.ProcessEnv} env
 * @returns {GroundedProxy}
 */
export function proxyFromEnv(env) {
  const url = String(env[MCP_URL_ENV] ?? "").trim() || DEFAULT_MCP_URL;
  const ledger = new SpendLedger(defaultStateFile(env));
  const proxy = new GroundedProxy({
    url,
    env,
    ledger,
    stderr: (line) => {
      process.stderr.write(redact(line, proxy.secrets) + "\n");
    },
  });
  return proxy;
}

/**
 * @param {GroundedProxy} proxy
 */
export async function serveStdio(proxy) {
  const server = new Server(
    { name: "grounded-screen", version: PACKAGE_VERSION },
    { capabilities: { tools: {} } },
  );
  server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: proxy.tools }));
  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    try {
      return await proxy.call(request.params.name, request.params.arguments ?? {});
    } catch (err) {
      const message = redact(err && err.message ? err.message : "internal error", proxy.secrets);
      return errorResult("internal_error", message);
    }
  });
  const stdio = new StdioServerTransport();
  await server.connect(stdio);
}
