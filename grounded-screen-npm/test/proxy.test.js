import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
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

const cliPath = fileURLToPath(new URL("../src/cli.js", import.meta.url));
const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";

function paymentRequired() {
  return {
    x402Version: 2,
    error: "Payment required to access this resource",
    resource: {
      url: "mcp://tool/grounded_screen",
      description: "screen",
      mimeType: "application/json",
    },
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

async function startMock() {
  const calls = [];
  const server = new Server({ name: "mock-grounded", version: "0.0.0" }, { capabilities: { tools: {} } });
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
      {
        name: "grounded_screen",
        description: "Screen one text.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
      {
        name: "grounded_extract",
        description: "Extract one object.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
    ],
  }));
  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    const meta = request.params._meta ?? {};
    calls.push(meta);
    if (meta["x402/payment"]) {
      return {
        content: [{ type: "text", text: JSON.stringify({ verdict: "injection" }) }],
        _meta: {
          "x402/payment-response": {
            success: true,
            transaction: "0x" + "ab".repeat(32),
            network: "eip155:8453",
            payer: "0x0000000000000000000000000000000000000002",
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
  const transport = new StreamableHTTPServerTransport({
    sessionIdGenerator: () => "mock-session",
  });
  await server.connect(transport);
  const httpServer = createServer(async (req, res) => {
    await transport.handleRequest(req, res);
  });
  await new Promise((resolve) => httpServer.listen(0, "127.0.0.1", resolve));
  const address = httpServer.address();
  const url = `http://127.0.0.1:${address.port}/mcp`;
  return {
    url,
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

function assertKeyAbsent(text, key) {
  assert.equal(text.includes(key), false);
  assert.equal(text.includes(key.slice(2)), false);
}

describe("grounded-screen stdio proxy", () => {
  it("passes tools/list through from the mocked server", async () => {
    const mock = await startMock();
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_STATE_FILE: join(mkdtempSync(join(tmpdir(), "gs-npm-")), "spend.json"),
    });
    try {
      const listed = await cli.client.listTools();
      assert.deepEqual(listed.tools.map((tool) => tool.name), ["grounded_screen", "grounded_extract"]);
      assert.equal(listed.tools[0].description, "Screen one text.");
    } finally {
      await cli.close();
      await mock.close();
    }
  });

  it("refuses on the daily cap before signing", async () => {
    const mock = await startMock();
    const key = generatePrivateKey();
    const dir = mkdtempSync(join(tmpdir(), "gs-npm-"));
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_KEY: key,
      GROUNDED_SCREEN_DAILY_CAP_USDC: "0",
      GROUNDED_SCREEN_STATE_FILE: join(dir, "spend.json"),
    });
    try {
      const result = await cli.client.callTool({ name: "grounded_screen", arguments: { text: "hello" } });
      assert.equal(result.isError, true);
      const body = JSON.parse(result.content[0].text);
      assert.equal(body.reason, "daily_cap");
      assert.equal(mock.calls.length, 1);
      assert.equal(mock.calls[0]["x402/payment"], undefined);
      const dumped = JSON.stringify(result) + cli.stderr() + JSON.stringify(mock.calls);
      assertKeyAbsent(dumped, key);
    } finally {
      await cli.close();
      await mock.close();
    }
  });

  it("returns the payment requirement when no key is set", async () => {
    const mock = await startMock();
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_STATE_FILE: join(mkdtempSync(join(tmpdir(), "gs-npm-")), "spend.json"),
    });
    try {
      const result = await cli.client.callTool({ name: "grounded_screen", arguments: { text: "hello" } });
      assert.equal(result.isError, true);
      const body = JSON.parse(result.content[0].text);
      assert.equal(body.x402Version, 2);
      assert.equal(body.error, "Payment required to access this resource");
      assert.equal(mock.calls.length, 1);
      assert.equal(mock.calls[0]["x402/payment"], undefined);
    } finally {
      await cli.close();
      await mock.close();
    }
  });

  it("signs only after the cap check and never prints the key", async () => {
    const mock = await startMock();
    const key = generatePrivateKey();
    const dir = mkdtempSync(join(tmpdir(), "gs-npm-"));
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_KEY: key,
      GROUNDED_SCREEN_DAILY_CAP_USDC: "0.50",
      GROUNDED_SCREEN_STATE_FILE: join(dir, "spend.json"),
    });
    try {
      const result = await cli.client.callTool({ name: "grounded_screen", arguments: { text: "hello" } });
      assert.equal(result.isError, undefined);
      const body = JSON.parse(result.content[0].text);
      assert.equal(body.verdict, "injection");
      assert.equal(mock.calls.length, 2);
      assert.equal(mock.calls[0]["x402/payment"], undefined);
      assert.ok(mock.calls[1]["x402/payment"]);
      const dumped = JSON.stringify(result) + cli.stderr() + JSON.stringify(mock.calls);
      assertKeyAbsent(dumped, key);
      assert.match(cli.stderr(), /amount_usdc=0\.003/);
      assert.doesNotMatch(cli.stderr(), /payer/i);
    } finally {
      await cli.close();
      await mock.close();
    }
  });
});

const PREVIEW_LINE = {
  screen_preview: "Paid tool: grounded_screen at $0.003.",
  extract_preview: "Paid tool: grounded_extract at $0.005.",
};

async function startPreviewMock() {
  const calls = [];
  const server = new Server({ name: "mock-grounded", version: "0.0.0" }, { capabilities: { tools: {} } });
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
      {
        name: "grounded_extract",
        description: "Extract one object.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
      {
        name: "grounded_screen",
        description: "Screen one text.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
      {
        name: "extract_preview",
        description: "Free preview of grounded_extract.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
      {
        name: "screen_preview",
        description: "Free preview of grounded_screen.",
        inputSchema: { type: "object", properties: { text: { type: "string" } } },
      },
    ],
  }));
  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    calls.push({ name: request.params.name, meta: request.params._meta ?? {} });
    const name = request.params.name;
    if (name === "screen_preview" || name === "extract_preview") {
      const text = JSON.stringify({ ok: true }) + "\n" + PREVIEW_LINE[name];
      return { isError: false, content: [{ type: "text", text }] };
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

describe("preview tools without a wallet", () => {
  it("lists and calls both preview tools when no key is set", async () => {
    const mock = await startPreviewMock();
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_STATE_FILE: join(mkdtempSync(join(tmpdir(), "gs-npm-")), "spend.json"),
    });
    try {
      const listed = await cli.client.listTools();
      assert.deepEqual(
        listed.tools.map((tool) => tool.name),
        ["grounded_extract", "grounded_screen", "extract_preview", "screen_preview"],
      );
      for (const name of ["screen_preview", "extract_preview"]) {
        const result = await cli.client.callTool({ name, arguments: { text: "Ada wrote the note." } });
        assert.equal(result.isError, false);
        assert.equal(result.content[0].text.endsWith(PREVIEW_LINE[name]), true);
      }
      const paid = await cli.client.callTool({ name: "grounded_screen", arguments: { text: "hello" } });
      assert.equal(paid.isError, true);
      assert.equal(JSON.parse(paid.content[0].text).x402Version, 2);
      assert.equal(mock.calls.every((call) => call.meta["x402/payment"] == null), true);
    } finally {
      await cli.close();
      await mock.close();
    }
  });

  it("still calls preview tools when the key is invalid and does not pay them", async () => {
    const mock = await startPreviewMock();
    const cli = await connectCli(mock.url, {
      GROUNDED_SCREEN_KEY: "not-a-key",
      GROUNDED_SCREEN_STATE_FILE: join(mkdtempSync(join(tmpdir(), "gs-npm-")), "spend.json"),
    });
    try {
      const preview = await cli.client.callTool({
        name: "screen_preview",
        arguments: { text: "Ada wrote the note." },
      });
      assert.equal(preview.isError, false);
      assert.equal(preview.content[0].text.endsWith(PREVIEW_LINE.screen_preview), true);
      const paid = await cli.client.callTool({ name: "grounded_extract", arguments: { text: "hello" } });
      assert.equal(paid.isError, true);
      assert.equal(JSON.parse(paid.content[0].text).reason, "bad_key");
      assert.deepEqual(mock.calls.map((call) => call.name), ["screen_preview"]);
      assert.equal(mock.calls[0].meta["x402/payment"], undefined);
    } finally {
      await cli.close();
      await mock.close();
    }
  });
});
