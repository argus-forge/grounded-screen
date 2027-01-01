import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";
import { SpendLedger } from "../src/ledger.js";
import { GroundedProxy } from "../src/proxy.js";

const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const PAY_TO = "0x" + "11".repeat(20);
const TX = "0x" + "ab".repeat(32);

function spendOf(path) {
  try {
    const data = JSON.parse(readFileSync(path, "utf8"));
    return Object.values(data).reduce((sum, value) => sum + Number(value), 0);
  } catch {
    return 0;
  }
}

function offer(amount, payTo = PAY_TO) {
  return {
    scheme: "exact",
    network: "eip155:8453",
    amount,
    asset: BASE_USDC,
    payTo,
  };
}

function proxy() {
  const dir = mkdtempSync(join(tmpdir(), "gs-pay-"));
  const state = join(dir, "spend.json");
  const ledger = new SpendLedger(state);
  const client = new GroundedProxy({
    url: "http://127.0.0.1:9/mcp",
    env: { GROUNDED_SCREEN_PAY_TO: PAY_TO, GROUNDED_SCREEN_DAILY_CAP_USDC: "0.50" },
    ledger,
  });
  client.invalidKey = false;
  client.secrets = [];
  return { client, state };
}

describe("payment client", () => {
  it("stops a long screen at the first failed window", async () => {
    const { client } = proxy();
    const calls = [];
    client.paid = null;
    client.client = {
      async callTool(request) {
        calls.push(request.arguments.text.length);
        const body = { reason: "server_error", error: "service returned HTTP 502", status_code: 502 };
        return { isError: true, content: [{ type: "text", text: JSON.stringify(body) }], structuredContent: body };
      },
    };
    const result = await client.call("grounded_screen", { text: "b".repeat(50000) });
    assert.equal(result.isError, true);
    assert.equal(calls.length, 1);
  });

  it("returns text_too_long before any window when the text exceeds max chunks", async () => {
    const { client } = proxy();
    const calls = [];
    client.paid = null;
    client.client = {
      async callTool() {
        calls.push(1);
        return { isError: false, content: [{ type: "text", text: "{}" }], structuredContent: {} };
      },
    };
    const result = await client.call("grounded_screen", { text: "a".repeat(250000) });
    const body = JSON.parse(result.content[0].text);
    assert.equal(result.isError, true);
    assert.equal(body.reason, "text_too_long");
    assert.equal(body.paid_atomic, 0);
    assert.equal(calls.length, 0);
  });

  it("records an empty successful receipt as unpaid and releases the reservation", async () => {
    const { client, state } = proxy();
    client.paid = {
      async callTool() {
        const ok = await client._approve({
          toolName: "grounded_screen",
          paymentRequired: { accepts: [offer("3000")] },
        });
        if (!ok) throw new Error("Payment request denied");
        client._after({
          paymentPayload: { accepted: { amount: "3000" } },
          settleResponse: { success: true, transaction: "", amount: "0" },
        });
        const payload = { verdict: "injection", spans: [], grounded: { verdict: false, spans: [] } };
        return {
          content: [{ type: "text", text: JSON.stringify(payload) }],
          isError: false,
          structuredContent: payload,
          paymentResponse: { success: true, transaction: "", amount: "0" },
        };
      },
    };
    await client.call("grounded_screen", { text: "hello" });
    assert.equal(spendOf(state), 0);
  });

  it("keeps a settled transaction when the paid response is truncated", async () => {
    const { client, state } = proxy();
    client.paid = {
      async callTool() {
        const ok = await client._approve({
          toolName: "grounded_screen",
          paymentRequired: { accepts: [offer("3000")] },
        });
        if (!ok) throw new Error("Payment request denied");
        const error = new Error("truncated");
        error.settleResponse = { success: true, transaction: TX, amount: "3000" };
        throw error;
      },
    };
    const result = await client.call("grounded_screen", { text: "hello" });
    const body = JSON.parse(result.content[0].text);
    assert.equal(body.reason, "malformed_response");
    assert.equal(result._meta["x402/payment-response"].transaction, TX);
    assert.equal(spendOf(state), 3000);
  });

  it("refuses a grounded_screen offer above 3000 atomic units", async () => {
    const { client, state } = proxy();
    client.paid = {
      async callTool() {
        const ok = await client._approve({
          toolName: "grounded_screen",
          paymentRequired: { accepts: [offer("3001")] },
        });
        if (!ok) throw new Error("Payment request denied");
        return { content: [{ type: "text", text: "{}" }], isError: false, paymentResponse: null };
      },
    };
    const result = await client.call("grounded_screen", { text: "hello" });
    const body = JSON.parse(result.content[0].text);
    assert.equal(body.reason, "per_call_cap");
    assert.equal(spendOf(state), 0);
  });

  it("refuses a grounded_extract offer above 5000 atomic units", async () => {
    const { client, state } = proxy();
    client.paid = {
      async callTool() {
        const ok = await client._approve({
          toolName: "grounded_extract",
          paymentRequired: { accepts: [offer("5001")] },
        });
        if (!ok) throw new Error("Payment request denied");
        return { content: [{ type: "text", text: "{}" }], isError: false, paymentResponse: null };
      },
    };
    const result = await client.call("grounded_extract", { text: "hello" });
    const body = JSON.parse(result.content[0].text);
    assert.equal(body.reason, "per_call_cap");
    assert.equal(spendOf(state), 0);
  });

  it("refuses a payTo that is not the published address", async () => {
    const { client, state } = proxy();
    client.paid = {
      async callTool() {
        const ok = await client._approve({
          toolName: "grounded_screen",
          paymentRequired: { accepts: [offer("3000", "0x" + "22".repeat(20))] },
        });
        if (!ok) throw new Error("Payment request denied");
        return { content: [{ type: "text", text: "{}" }], isError: false, paymentResponse: null };
      },
    };
    const result = await client.call("grounded_screen", { text: "hello" });
    const body = JSON.parse(result.content[0].text);
    assert.equal(body.reason, "offer_mismatch");
    assert.equal(spendOf(state), 0);
  });

  it("lets two concurrent calls reserve and release their own amounts", async () => {
    const { client, state } = proxy();
    client.paid = {
      async callTool(name) {
        const amount = name === "grounded_extract" ? "5000" : "3000";
        const ok = await client._approve({
          toolName: name,
          paymentRequired: { accepts: [offer(amount)] },
        });
        if (!ok) throw new Error("Payment request denied");
        await new Promise((resolve) => setTimeout(resolve, 40));
        client._after({
          paymentPayload: { accepted: { amount } },
          settleResponse: { success: false, transaction: "", amount },
        });
        throw new Error("settlement failed");
      },
    };
    await Promise.all([
      client.call("grounded_screen", { text: "one" }),
      client.call("grounded_extract", { text: "two" }),
    ]);
    assert.equal(spendOf(state), 0);
  });
});
