import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { generatePrivateKey } from "viem/accounts";
import { SpendLedger } from "../src/ledger.js";
import { GroundedProxy } from "../src/proxy.js";
import { mergeSpans, splitText } from "../src/windows.js";

const cliPath = fileURLToPath(new URL("../src/cli.js", import.meta.url));
const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const LENGTHS = [20001, 31059, 60000, 100000];
const OUTER = "OUTERBEGININNEREND";
const INNER = "INNER";
const ALPHA = "SPANALPHA";
const OVERLAP_MARK = "SPANOVERLAP";
const BRAVO = "SPANBRAVO";
const CHARLIE = "SPANCHARLIE";
const DELTA = "SPANDELTA";
const ECHO = "SPANECHO";
const PARTIAL_A = "ABCDEFGH";
const PARTIAL_B = "EFGHJKLM";
const TAIL = "Q";

function placements(n) {
  const items = [
    [ALPHA, 100],
    [OUTER, 500],
    [PARTIAL_A, 800],
    [PARTIAL_B, 804],
    [OVERLAP_MARK, 19000],
  ];
  if (n >= 25000 + BRAVO.length) items.push([BRAVO, 25000]);
  else if (n > 20000) items.push([TAIL, n - 1]);
  if (n >= 40000 + CHARLIE.length) items.push([CHARLIE, 40000]);
  if (n >= 70000 + DELTA.length) items.push([DELTA, 70000]);
  if (n >= 95000 + ECHO.length) items.push([ECHO, 95000]);
  return items;
}

function quotesFor(n) {
  return placements(n).map(([text]) => text).concat([INNER]);
}

function plant(n) {
  const chars = Array(n).fill("x");
  for (const [text, start] of placements(n)) {
    for (let i = 0; i < text.length; i += 1) chars[start + i] = text[i];
  }
  return chars.join("");
}

function locate(piece, quotes) {
  const found = [];
  for (const quote of quotes) {
    let start = 0;
    for (;;) {
      const at = piece.indexOf(quote, start);
      if (at < 0) break;
      found.push({ text: quote, start: at, end: at + quote.length, grounded: true });
      start = at + quote.length;
    }
  }
  return found;
}

function screenBody(piece, quotes) {
  const spans = locate(piece, quotes);
  if (spans.length === 0) {
    return { verdict: "clean", spans: [], grounded: { verdict: true, spans: [] } };
  }
  return {
    verdict: "injection",
    spans: spans.map((span) => ({ text: span.text, start: span.start, end: span.end })),
    grounded: { verdict: true, spans: spans.map(() => true) },
  };
}

function rowsFrom(result) {
  const body = result.structuredContent;
  return body.spans.map((span, index) => ({
    text: span.text,
    start: span.start,
    end: span.end,
    grounded: body.grounded.spans[index],
  }));
}

function fakeProxy(handler) {
  const dir = mkdtempSync(join(tmpdir(), "gs-win-"));
  const proxy = new GroundedProxy({
    url: "http://127.0.0.1:9/mcp",
    env: {},
    ledger: new SpendLedger(join(dir, "spend.json")),
  });
  proxy.invalidKey = false;
  proxy.paid = null;
  proxy.secrets = [];
  const seen = [];
  proxy.client = {
    async callTool(request) {
      const args = request.arguments ?? {};
      seen.push({ name: request.name, text: args.text });
      const payload = handler(args);
      const raw = JSON.stringify(payload);
      return { content: [{ type: "text", text: raw }], structuredContent: payload, isError: false };
    },
  };
  return { proxy, seen };
}

describe("window split and merge", () => {
  it("keeps a short string as one window", () => {
    for (let n = 1; n <= 20000; n += 1) {
      const text = "a".repeat(n);
      const pieces = splitText(text);
      assert.equal(pieces.length, 1);
      assert.equal(pieces[0].start, 0);
      assert.equal(pieces[0].text, text);
    }
    const mixed = `${"ab\n".repeat(6666)}xy`;
    assert.equal(mixed.length, 20000);
    assert.deepEqual(splitText(mixed), [{ start: 0, text: mixed }]);
  });

  it("counts the windows for the long lengths", () => {
    assert.deepEqual(splitText("y".repeat(100000)).map((piece) => piece.start), [0, 18000, 36000, 54000, 72000, 90000]);
    assert.equal(splitText("y".repeat(20001)).length, 2);
    assert.equal(splitText("y".repeat(31059)).length, 2);
    assert.equal(splitText("y".repeat(60000)).length, 4);
    const broken = `${"a".repeat(19000)}\n${"b".repeat(5000)}`;
    const cut = splitText(broken);
    assert.equal(cut[0].text, broken.slice(0, 19001));
    assert.equal(cut[1].start, 17001);
  });

  it("drops duplicates and contained spans and keeps eight", () => {
    const merged = mergeSpans([
      { text: "SAME", start: 5, end: 9, grounded: false },
      { text: "SAME", start: 5, end: 9, grounded: true },
      { text: "OUTERBEGININNEREND", start: 20, end: 38, grounded: true },
      { text: "INNER", start: 30, end: 35, grounded: true },
      { text: "LEFT", start: 40, end: 44, grounded: true },
      { text: "LAP", start: 42, end: 48, grounded: true },
    ]);
    assert.deepEqual(
      merged.map((span) => [span.text, span.start, span.end, span.grounded]),
      [
        ["SAME", 5, 9, true],
        ["OUTERBEGININNEREND", 20, 38, true],
        ["LEFT", 40, 44, true],
        ["LAP", 42, 48, true],
      ],
    );
    const many = [];
    for (let i = 0; i < 10; i += 1) {
      many.push({ text: `Q${i}`, start: i * 10, end: i * 10 + 2, grounded: true });
    }
    assert.deepEqual(mergeSpans(many).map((span) => span.start), [0, 10, 20, 30, 40, 50, 60, 70]);
  });
});

describe("proxy windows", () => {
  it("sends short grounded_screen text unchanged", async () => {
    const raw = { verdict: "clean", spans: [], grounded: { verdict: true, spans: [] } };
    const { proxy, seen } = fakeProxy(() => raw);
    const encoded = JSON.stringify(raw);
    for (let n = 1; n <= 20000; n += 1) {
      const text = "a".repeat(n);
      seen.length = 0;
      const result = await proxy.call("grounded_screen", { text });
      assert.equal(seen.length, 1);
      assert.equal(seen[0].name, "grounded_screen");
      assert.equal(seen[0].text, text);
      assert.equal(result.content[0].text, encoded);
    }
    const mixed = `${"ab\n".repeat(6666)}xy`;
    seen.length = 0;
    await proxy.call("grounded_screen", { text: mixed, source: "web" });
    assert.equal(seen.length, 1);
    assert.equal(seen[0].text, mixed);
  });

  it("does not split grounded_extract", async () => {
    const { proxy, seen } = fakeProxy(() => ({ verdict: "clean", spans: [], grounded: { verdict: true, spans: [] } }));
    const text = "e".repeat(25000);
    await proxy.call("grounded_extract", { text });
    assert.equal(seen.length, 1);
    assert.equal(seen[0].name, "grounded_extract");
    assert.equal(seen[0].text, text);
  });

  it("merges planted windows and counts calls", async () => {
    const expected = { 20001: 2, 31059: 2, 60000: 4, 100000: 6 };
    for (const n of LENGTHS) {
      const text = plant(n);
      const quotes = quotesFor(n);
      const { proxy, seen } = fakeProxy((args) => screenBody(args.text, quotes));
      const result = await proxy.call("grounded_screen", { text });
      const rows = rowsFrom(result);
      assert.equal(seen.length, expected[n]);
      assert.equal(result.structuredContent.verdict, "injection");
      assert.equal(rows.length, new Set(rows.map((row) => `${row.start}:${row.end}`)).size);
      assert.equal(rows.filter((row) => row.text === OVERLAP_MARK).length, 1);
      assert.equal(rows.some((row) => row.text === INNER), false);
      assert.equal(rows.some((row) => row.text === OUTER), true);
      for (const row of rows) {
        assert.equal(text.slice(row.start, row.end), row.text);
      }
    }
  });

  it("reports partial_screen after ten clean windows", async () => {
    const { proxy, seen } = fakeProxy(() => ({ verdict: "clean", spans: [], grounded: { verdict: true, spans: [] } }));
    const text = "z".repeat(200000);
    const starts = splitText(text).map((piece) => piece.start);
    assert.equal(starts.length, 11);
    const result = await proxy.call("grounded_screen", { text });
    const body = JSON.parse(result.content[0].text);
    assert.equal(result.isError, true);
    assert.equal(body.reason, "text_too_long");
    assert.equal(body.screened, false);
    assert.equal(body.verdict, null);
    assert.equal(body.paid_atomic, 0);
    assert.equal(seen.length, 0);
  });

  it("keeps an injection when a later window returns 502", async () => {
    const outcome = await scriptedWindows("injection", 502);
    assert.equal(outcome.isError, true);
    assert.equal(outcome.body.verdict, "injection");
    assert.equal(outcome.body.screened, false);
    assert.equal(outcome.body.reason, "partial_screen");
    assert.equal(outcome.body.paid_atomic, 3000);
    assert.equal(outcome.body.settled, true);
    assert.equal(outcome.body.transaction, TX_A);
    assert.equal(outcome.body.spans[0].text, "INJECT");
    assert.equal(outcome.body.error.includes("failed_starts=18000"), true);
    assert.equal(outcome.body.error.includes(`windows=0:${TX_A},18000:`), true);
  });

  it("does not call a failed window clean", async () => {
    const outcome = await scriptedWindows("clean", 502);
    assert.equal(outcome.isError, true);
    assert.equal(outcome.body.verdict, null);
    assert.notEqual(outcome.body.verdict, "clean");
    assert.equal(outcome.body.screened, false);
    assert.equal(outcome.body.reason, "partial_screen");
    assert.equal(outcome.body.paid_atomic, 3000);
    assert.equal(outcome.body.settled, true);
  });

  it("leaves a fully screened window aggregate unchanged", async () => {
    const clean = await scriptedWindows("clean", 200);
    assert.equal(clean.isError, false);
    assert.deepEqual(clean.body, {
      verdict: "clean",
      spans: [],
      grounded: { verdict: true, spans: [] },
    });
    const injection = await scriptedWindows("injection", 200);
    assert.equal(injection.isError, false);
    assert.equal(injection.body.verdict, "injection");
    assert.deepEqual(injection.body.spans, [{ text: "INJECT", start: 10, end: 16 }]);
    assert.equal(JSON.stringify(injection.body).includes("partial_screen"), false);
  });
});

const TX_A = "0x" + "11".repeat(32);
const TX_B = "0x" + "22".repeat(32);

function twoWindowText() {
  return `${"q".repeat(10)}INJECT${"q".repeat(20001 - 16)}`;
}

async function scriptedWindows(firstVerdict, secondStatus) {
  const text = twoWindowText();
  const specs = [
    {
      status: 200,
      verdict: firstVerdict,
      paid_atomic: 3000,
      transaction: TX_A,
      settled: true,
      span: firstVerdict === "injection" ? { text: "INJECT", start: 10, end: 16, grounded: true } : null,
    },
    secondStatus === 200
      ? { status: 200, verdict: "clean", paid_atomic: 3000, transaction: TX_B, settled: true, span: null }
      : { status: secondStatus, verdict: null, paid_atomic: 0, transaction: null, settled: null, span: null },
  ];
  const dir = mkdtempSync(join(tmpdir(), "gs-part-"));
  const proxy = new GroundedProxy({
    url: "http://127.0.0.1:9/mcp",
    env: {},
    ledger: new SpendLedger(join(dir, "spend.json")),
  });
  proxy.invalidKey = false;
  proxy.paid = null;
  proxy.secrets = [];
  let n = 0;
  proxy.client = {
    async callTool() {
      const spec = specs[n];
      n += 1;
      if (spec.status !== 200) {
        const body = { reason: "server_error", error: `service returned HTTP ${spec.status}`, status_code: spec.status };
        return { isError: true, content: [{ type: "text", text: JSON.stringify(body) }], structuredContent: body };
      }
      const spans = spec.span ? [spec.span] : [];
      const payload = {
        verdict: spec.verdict,
        spans: spans.map((span) => ({ text: span.text, start: span.start, end: span.end })),
        grounded: {
          verdict: spec.verdict === "clean" ? spans.length === 0 : spans.some((span) => span.grounded),
          spans: spans.map((span) => Boolean(span.grounded)),
        },
      };
      const result = { isError: false, content: [{ type: "text", text: JSON.stringify(payload) }], structuredContent: payload };
      if (spec.paid_atomic > 0) {
        result._meta = {
          "x402/payment-response": { success: spec.settled === true, transaction: spec.transaction, amount: String(spec.paid_atomic) },
        };
      }
      return result;
    },
  };
  const result = await proxy.call("grounded_screen", { text });
  return { isError: result.isError === true, body: JSON.parse(result.content[0].text) };
}

function paymentRequired() {
  return {
    x402Version: 2,
    error: "Payment required to access this resource",
    resource: { url: "mcp://tool/grounded_screen", description: "screen", mimeType: "application/json" },
    accepts: [
      {
        scheme: "exact",
        network: "eip155:8453",
        amount: "3000",
        asset: BASE_USDC,
        payTo: "0x0000000000000000000000000000000000000001",
        maxTimeoutSeconds: 60,
        extra: { name: "USDC", version: "2" },
      },
    ],
  };
}

async function startMock(onPaid) {
  const calls = [];
  const server = new Server({ name: "mock-grounded", version: "0.0.0" }, { capabilities: { tools: {} } });
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
      {
        name: "grounded_screen",
        description: "Screen one text.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
    ],
  }));
  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    const meta = request.params._meta ?? {};
    const text = request.params.arguments ? request.params.arguments.text : undefined;
    calls.push({ paid: Boolean(meta["x402/payment"]), text, name: request.params.name });
    if (meta["x402/payment"]) {
      const payload = onPaid(typeof text === "string" ? text : "");
      return {
        content: [{ type: "text", text: JSON.stringify(payload) }],
        structuredContent: payload,
        _meta: {
          "x402/payment-response": {
            success: true,
            transaction: "0x" + "ab".repeat(32),
            network: "eip155:8453",
          },
        },
      };
    }
    const required = paymentRequired();
    return {
      isError: true,
      structuredContent: required,
      content: [{ type: "text", text: JSON.stringify(required) }],
    };
  });
  const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: () => "mock-session" });
  await server.connect(transport);
  const httpServer = createServer(async (req, res) => {
    await transport.handleRequest(req, res);
  });
  await new Promise((resolve) => httpServer.listen(0, "127.0.0.1", resolve));
  const address = httpServer.address();
  return {
    url: `http://127.0.0.1:${address.port}/mcp`,
    calls,
    async close() {
      await transport.close();
      await new Promise((resolve) => httpServer.close(resolve));
    },
  };
}

async function connectCli(mockUrl, env) {
  let stderrText = "";
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [cliPath],
    env: {
      PATH: process.env.PATH ?? "",
      GROUNDED_SCREEN_PAY_TO: "0x0000000000000000000000000000000000000001",
      ...env,
      GROUNDED_SCREEN_MCP_URL: mockUrl,
    },
    stderr: "pipe",
  });
  transport.stderr.on("data", (chunk) => {
    stderrText += chunk.toString("utf8");
  });
  const client = new Client({ name: "test", version: "0.0.0" });
  await client.connect(transport);
  return {
    client,
    stderr: () => stderrText,
    async close() {
      await client.close();
    },
  };
}

describe("local mcp mock", () => {
  it("charges six windows for 100000 characters", { timeout: 120000 }, async () => {
    const mock = await startMock(() => ({ verdict: "clean", spans: [], grounded: { verdict: true, spans: [] } }));
    const key = generatePrivateKey();
    const dir = mkdtempSync(join(tmpdir(), "gs-win-"));
    const state = join(dir, "spend.json");
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_KEY: key,
      GROUNDED_SCREEN_DAILY_CAP_USDC: "0.50",
      GROUNDED_SCREEN_STATE_FILE: state,
    });
    try {
      const text = "y".repeat(100000);
      const result = await cli.client.callTool({ name: "grounded_screen", arguments: { text } });
      const body = JSON.parse(result.content[0].text);
      assert.equal(body.verdict, "clean");
      const paid = mock.calls.filter((call) => call.paid);
      assert.equal(paid.length, 6);
      assert.deepEqual(paid.map((call) => call.text.length), [20000, 20000, 20000, 20000, 20000, 10000]);
      assert.equal(paid[0].text, text.slice(0, 20000));
      assert.equal(paid[5].text, text.slice(90000));
      const ledger = JSON.parse(readFileSync(state, "utf8"));
      assert.equal(Object.values(ledger).reduce((sum, value) => sum + value, 0), 18000);
      assert.equal(cli.stderr().split("amount_usdc=0.003").length - 1, 6);
      assert.equal(cli.stderr().includes(key), false);
    } finally {
      await cli.close();
      await mock.close();
    }
  });

  it("returns the same planted spans through the paid mock", { timeout: 120000 }, async () => {
    const text = plant(20001);
    const quotes = quotesFor(20001);
    const mock = await startMock((piece) => screenBody(piece, quotes));
    const key = generatePrivateKey();
    const dir = mkdtempSync(join(tmpdir(), "gs-win-"));
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_KEY: key,
      GROUNDED_SCREEN_STATE_FILE: join(dir, "spend.json"),
    });
    try {
      const result = await cli.client.callTool({ name: "grounded_screen", arguments: { text } });
      const body = JSON.parse(result.content[0].text);
      const flags = body.grounded.spans;
      assert.equal(mock.calls.filter((call) => call.paid).length, 2);
      assert.equal(body.spans.length, new Set(body.spans.map((span) => `${span.start}:${span.end}`)).size);
      assert.equal(body.spans.filter((span) => span.text === OVERLAP_MARK).length, 1);
      assert.equal(body.spans.some((span) => span.text === INNER), false);
      body.spans.forEach((span, index) => {
        assert.equal(text.slice(span.start, span.end), span.text);
        assert.equal(flags[index], true);
      });
    } finally {
      await cli.close();
      await mock.close();
    }
  });
});
