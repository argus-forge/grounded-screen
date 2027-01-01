import { x402Client } from "@x402/core/client";
import {
  decodePaymentRequiredHeader,
  decodePaymentResponseHeader,
  encodePaymentSignatureHeader,
} from "@x402/core/http";
import { ExactEvmScheme } from "@x402/evm";
import { z } from "zod";
import { SpendLedger, dailyCapAtomic, defaultStateFile, usdcToAtomic } from "./ledger.js";
import { EXPECTED_PAY_TO, PAY_TO_ENV } from "./proxy.js";
import { MAX_CHUNKS, mergeWindowResults, splitText } from "./windows.js";

export const DEFAULT_SCREEN_URL = "https://extract.sentinelintel.org/screen";
export const SCREEN_URL_ENV = "GROUNDED_SCREEN_URL";
export const PER_CALL_CAP_ENV = "GROUNDED_SCREEN_MAX_USDC";
export const BASE_NETWORK = "eip155:8453";
export const BASE_USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
export const SCREEN_CEILING_ATOMIC = 3000n;
const SOURCES = new Set(["tool", "web", "email", "doc", "chat"]);
const BASE_MAINNET_NETWORK_IDS = new Set(["base-mainnet", "eip155:8453"]);

export const ACTION_DESCRIPTION =
  "Screen untrusted text (such as a web page, email, document, or tool output) " +
  "for indirect prompt injection using grounded-screen over x402 on Base mainnet. " +
  "Returns JSON with verdict, spans, screened, and paid_atomic.";

export const ScreenTextSchema = z.object({
  text: z.string().min(1).describe("Untrusted text to screen for prompt injection."),
  source: z.string().optional().describe("Optional source tag: tool, web, email, doc, or chat."),
});

export function perCallCapAtomic(env = process.env, ceiling = SCREEN_CEILING_ATOMIC) {
  const raw = String(env?.[PER_CALL_CAP_ENV] ?? "").trim();
  if (!raw) return ceiling;
  const parsed = usdcToAtomic(raw);
  if (parsed === null || parsed <= 0n) return ceiling;
  return parsed < ceiling ? parsed : ceiling;
}

export function supportsBaseMainnet(network) {
  if (!network || typeof network !== "object") return false;
  const family = network.protocolFamily ?? network.protocol_family;
  if (family != null && String(family).toLowerCase() !== "evm") return false;
  const networkId = network.networkId ?? network.network_id;
  if (networkId != null && BASE_MAINNET_NETWORK_IDS.has(String(networkId).toLowerCase())) return true;
  const chainId = network.chainId ?? network.chain_id;
  if (chainId != null && String(chainId) === "8453") return true;
  return false;
}

export function walletProviderToClientEvmSigner(walletProvider) {
  if (!walletProvider || typeof walletProvider !== "object") {
    throw new TypeError("walletProvider must be an AgentKit EvmWalletProvider");
  }
  if (typeof walletProvider.getAddress === "function" && typeof walletProvider.signTypedData === "function") {
    return {
      address: walletProvider.getAddress(),
      signTypedData: async (typedData) => walletProvider.signTypedData(typedData),
    };
  }
  if (typeof walletProvider.toSigner === "function") {
    return walletProvider.toSigner();
  }
  throw new TypeError("walletProvider must provide getAddress() and signTypedData(typedData)");
}

function getHeader(headers, name) {
  if (!headers) return null;
  if (typeof headers.get === "function") return headers.get(name) ?? headers.get(name.toLowerCase());
  const target = name.toLowerCase();
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() === target) return v;
  }
  return null;
}

function chooseOffer(required, env) {
  const accepts = Array.isArray(required?.accepts) ? required.accepts : [];
  const expectedPayTo = String(env?.[PAY_TO_ENV] ?? "").trim().toLowerCase() || EXPECTED_PAY_TO.toLowerCase();
  const ceiling = perCallCapAtomic(env, SCREEN_CEILING_ATOMIC);
  let wrongPay = false;
  let overCeiling = false;
  for (const offer of accepts) {
    if (!offer || offer.scheme !== "exact" || offer.network !== BASE_NETWORK) continue;
    if (String(offer.asset ?? "").toLowerCase() !== BASE_USDC) continue;
    const extra = offer.extra;
    if (!extra || typeof extra !== "object") continue;
    if (extra.name !== "USD Coin" || String(extra.version) !== "2") continue;
    if (String(extra.assetTransferMethod ?? "").trim().toLowerCase() === "permit2" || extra.permit2) continue;
    if (typeof offer.amount !== "string" || !/^\d+$/.test(offer.amount)) continue;
    const amount = BigInt(offer.amount);
    const payTo = String(offer.payTo ?? "").toLowerCase();
    if (payTo !== expectedPayTo) {
      wrongPay = true;
      continue;
    }
    if (amount <= 0n || amount > ceiling) {
      overCeiling = true;
      continue;
    }
    return { offer, amount, error: null };
  }
  if (overCeiling) {
    return { offer: null, amount: 0n, error: { reason: "per_call_cap", message: "payment offer is over the per-call cap" } };
  }
  if (wrongPay) {
    return { offer: null, amount: 0n, error: { reason: "offer_mismatch", message: "payment offer payTo does not match expected address" } };
  }
  return { offer: null, amount: 0n, error: { reason: "offer_mismatch", message: "payment offer was not an exact Base USDC requirement" } };
}

function parseSpans(raw) {
  if (!Array.isArray(raw)) return null;
  const out = [];
  for (const item of raw) {
    if (!item || typeof item !== "object" || typeof item.text !== "string") return null;
    const start = Number.isInteger(item.start) ? item.start : null;
    const end = Number.isInteger(item.end) ? item.end : null;
    out.push({ text: item.text, start, end });
  }
  return out;
}

async function screenWindow(pieceText, options) {
  const {
    walletProvider,
    source = null,
    url,
    env = process.env,
    ledger,
    fetchImpl = globalThis.fetch,
  } = options;

  const bodyObj = { text: pieceText };
  if (source && SOURCES.has(source)) bodyObj.source = source;
  const body = JSON.stringify(bodyObj);
  const baseHeaders = {
    "Content-Type": "application/json",
    "User-Agent": "grounded-screen-npm/0.1.8",
  };

  let first;
  try {
    first = await fetchImpl(url, { method: "POST", headers: baseHeaders, body });
  } catch (err) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "network_error", error: String(err?.message ?? err) };
  }

  if (first.status === 200) {
    return parseScreenOk(first, 0, null);
  }
  if (first.status !== 402) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "server_error", error: `HTTP ${first.status}` };
  }

  const reqHeader = getHeader(first.headers, "PAYMENT-REQUIRED");
  if (!reqHeader) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "malformed_response", error: "402 without PAYMENT-REQUIRED header" };
  }

  let required;
  try {
    required = decodePaymentRequiredHeader(reqHeader);
  } catch {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "malformed_response", error: "unreadable PAYMENT-REQUIRED header" };
  }

  const chosen = chooseOffer(required, env);
  if (!chosen.offer) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: chosen.error.reason, error: chosen.error.message };
  }

  const amount = chosen.amount;
  const cap = dailyCapAtomic(env);
  if (!ledger.reserve(amount, cap)) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "daily_cap", error: "daily cap would be passed; not paying" };
  }

  let signatureHeader;
  try {
    const signer = walletProviderToClientEvmSigner(walletProvider);
    const paymentClient = new x402Client().register(BASE_NETWORK, new ExactEvmScheme(signer));
    const singleRequired = { ...required, accepts: [chosen.offer] };
    const paymentPayload = await paymentClient.createPaymentPayload(singleRequired);
    signatureHeader = encodePaymentSignatureHeader(paymentPayload);
  } catch (err) {
    ledger.release(amount);
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "payment_error", error: `could not sign payment: ${err?.message ?? err}` };
  }

  let paid;
  try {
    paid = await fetchImpl(url, {
      method: "POST",
      headers: { ...baseHeaders, "PAYMENT-SIGNATURE": signatureHeader },
      body,
    });
  } catch (err) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "network_error", error: String(err?.message ?? err) };
  }

  const respHeader = getHeader(paid.headers, "PAYMENT-RESPONSE");
  let settle = null;
  if (respHeader) {
    try {
      settle = decodePaymentResponseHeader(respHeader);
    } catch {
      settle = null;
    }
  }

  if (paid.status !== 200) {
    if (!settle?.success) ledger.release(amount);
    const reason = paid.status === 402 ? "payment_rejected" : "server_error";
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason, error: `HTTP ${paid.status}` };
  }

  const chargedHeader = getHeader(paid.headers, "X-Json-Endpoint-Charged");
  const explicitlyUncharged =
    chargedHeader !== null && String(chargedHeader).trim().toLowerCase() === "no";
  const tx = typeof settle?.transaction === "string" ? settle.transaction.trim() : "";
  const keeps = !explicitlyUncharged && settle?.success === true && tx !== "";
  const result = await parseScreenOk(paid, keeps ? Number(amount) : 0, settle);
  if (!keeps) ledger.release(amount);
  return result;
}

async function parseScreenOk(resp, paidAtomic, settle) {
  const tx = typeof settle?.transaction === "string" ? settle.transaction.trim() : "";
  const settleMeta = {
    ...(tx ? { transaction: tx } : {}),
    ...(typeof settle?.success === "boolean" ? { settled: settle.success } : {}),
  };
  let data;
  try {
    data = await resp.json();
  } catch {
    return { verdict: null, spans: [], screened: false, paid_atomic: paidAtomic, reason: "malformed_response", error: "response body is not JSON", ...settleMeta };
  }
  const verdict = data?.verdict;
  const spans = parseSpans(data?.spans);
  if ((verdict !== "clean" && verdict !== "injection") || spans === null) {
    return { verdict: null, spans: [], screened: false, paid_atomic: paidAtomic, reason: "malformed_response", error: "response missing verdict or spans", ...settleMeta };
  }
  return {
    verdict,
    spans,
    screened: true,
    paid_atomic: paidAtomic,
    ...settleMeta,
  };
}

export async function screenText(text, options = {}) {
  const {
    walletProvider,
    source = null,
    maxChunks = MAX_CHUNKS,
    url,
    env = process.env,
    stateFile,
    ledger,
    fetchImpl = globalThis.fetch,
  } = options;

  const pieces = splitText(String(text ?? "")).filter((p) => p.text.trim());
  if (pieces.length === 0) {
    return { verdict: null, spans: [], screened: false, paid_atomic: 0, reason: "empty_text", error: "text is empty" };
  }
  const limit = Math.max(1, Number(maxChunks) || MAX_CHUNKS);
  if (pieces.length > limit) {
    return {
      verdict: null,
      spans: [],
      screened: false,
      paid_atomic: 0,
      reason: "text_too_long",
      error: `text needs ${pieces.length} windows, over the maximum of ${limit}`,
    };
  }

  const resolvedUrl = url || String(env?.[SCREEN_URL_ENV] ?? "").trim() || DEFAULT_SCREEN_URL;
  const resolvedLedger = ledger || new SpendLedger(stateFile || defaultStateFile(env));

  let totalPaid = 0;
  let hit = false;
  const hits = [];
  const attempted = [];

  for (const piece of pieces) {
    const res = await screenWindow(piece.text, {
      walletProvider,
      source,
      url: resolvedUrl,
      env,
      ledger: resolvedLedger,
      fetchImpl,
    });
    totalPaid += res.paid_atomic;
    const ok = res.screened === true && (res.verdict === "clean" || res.verdict === "injection");
    attempted.push({ start: piece.start, ok, res });
    if (ok && res.verdict === "injection") {
      hit = true;
      hits.push({ start: piece.start, spans: res.spans });
    }
    if (!ok) break;
  }

  const txs = attempted.map((a) => a.res.transaction).filter(Boolean);
  const lastTx = txs.length > 0 ? txs[txs.length - 1] : undefined;
  const anySettled = attempted.some((a) => a.res.settled === true);
  const txMeta = {
    ...(lastTx ? { transaction: lastTx } : {}),
    ...(anySettled ? { settled: true } : {}),
  };

  const failed = attempted.filter((a) => !a.ok);
  if (failed.length === 0) {
    const mergedSpans = hit ? mergeWindowResults(hits).map(({ text: t, start, end }) => ({ text: t, start, end })) : [];
    return {
      verdict: hit ? "injection" : "clean",
      spans: mergedSpans,
      screened: true,
      paid_atomic: totalPaid,
      ...txMeta,
    };
  }
  if (attempted.length === 1) {
    return attempted[0].res;
  }
  const mergedSpans = hit ? mergeWindowResults(hits).map(({ text: t, start, end }) => ({ text: t, start, end })) : [];
  return {
    verdict: "partial_screen",
    spans: mergedSpans,
    screened: false,
    paid_atomic: totalPaid,
    reason: failed[0].res.reason ?? "partial_screen",
    error: failed[0].res.error ?? "a later window failed",
    ...txMeta,
  };
}

export class GroundedScreenActionProvider {
  constructor(options = {}) {
    this.name = "grounded_screen";
    this.actionProviders = [];
    this.url = options.url;
    this.env = options.env;
    this.stateFile = options.stateFile;
    this.ledger = options.ledger;
    this.maxChunks = options.maxChunks ?? MAX_CHUNKS;
    this.fetchImpl = options.fetchImpl;
  }

  supportsNetwork(network) {
    return supportsBaseMainnet(network);
  }

  async screen_text(walletProvider, args) {
    const parsed = ScreenTextSchema.parse(args);
    const result = await screenText(parsed.text, {
      walletProvider,
      source: parsed.source ?? null,
      maxChunks: this.maxChunks,
      url: this.url,
      env: this.env ?? process.env,
      stateFile: this.stateFile,
      ledger: this.ledger,
      fetchImpl: this.fetchImpl ?? globalThis.fetch,
    });
    const out = {
      verdict: result.verdict,
      spans: result.spans,
      screened: result.screened,
      paid_atomic: result.paid_atomic,
      ...(result.reason !== undefined ? { reason: result.reason } : {}),
      ...(result.error !== undefined ? { error: result.error } : {}),
      ...(result.transaction ? { transaction: result.transaction } : {}),
      ...(result.settled !== undefined ? { settled: result.settled } : {}),
    };
    return JSON.stringify(out);
  }

  getActions(walletProvider) {
    return [
      {
        name: "GroundedScreenActionProvider_screen_text",
        description: ACTION_DESCRIPTION,
        schema: ScreenTextSchema,
        invoke: (args) => this.screen_text(walletProvider, args),
      },
    ];
  }
}

export function groundedScreenActionProvider(options = {}) {
  return new GroundedScreenActionProvider(options);
}
