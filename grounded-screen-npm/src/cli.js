#!/usr/bin/env node
import { proxyFromEnv, serveStdio, redact } from "./proxy.js";

const proxy = proxyFromEnv(process.env);
try {
  await proxy.connect();
} catch (err) {
  const message = redact(err && err.message ? err.message : "connect failed", proxy.secrets);
  process.stderr.write(`grounded-screen connect failed: ${message}\n`);
  process.exit(1);
}
await serveStdio(proxy);
