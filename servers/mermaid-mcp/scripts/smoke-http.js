#!/usr/bin/env node
/** Starts the HTTP server, drives it over the network, then shuts it down. */
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

const packageRoot = path.resolve(fileURLToPath(import.meta.url), "..", "..");
const port = Number(process.env.MERMAID_HTTP_PORT || 8766);
const base = `http://127.0.0.1:${port}`;

const child = spawn(process.execPath, [path.join(packageRoot, "src", "http.js")], {
  env: { ...process.env, MERMAID_HTTP_PORT: String(port) },
  stdio: ["ignore", "inherit", "inherit"],
});

const stop = () => child.kill("SIGTERM");
process.on("exit", stop);

async function waitForHealth(attempts = 40) {
  for (let i = 0; i < attempts; i++) {
    try {
      const res = await fetch(`${base}/health`);
      if (res.ok) return await res.json();
    } catch {
      // not listening yet
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error("server never became healthy");
}

let failures = 0;
const check = (name, ok, detail = "") => {
  if (!ok) failures++;
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? `\n     ${detail}` : ""}`);
};

console.log(await waitForHealth(), "\n");

const client = new Client({ name: "smoke-http", version: "1.0.0" });
await client.connect(new StreamableHTTPClientTransport(new URL(`${base}/mcp`)));

const { tools } = await client.listTools();
check("tools/list over HTTP", tools.length === 9, `${tools.length} tools`);

const rendered = await client.callTool({
  name: "render_chart",
  arguments: {
    code: "flowchart LR\n  A[llama.cpp Web UI] -->|HTTP| B[mermaid-mcp]\n  B --> C[(charts/)]",
    name: "smoke-http",
    overwrite: true,
  },
});
const text = rendered.content.find((c) => c.type === "text")?.text ?? "";
check("render_chart over HTTP", !rendered.isError && text.includes(".png"), text.split("\n")[0]);
check(
  "png returned inline",
  rendered.content.some((c) => c.type === "image"),
);

const suggestion = await client.callTool({
  name: "visualize",
  arguments: { request: "the login flow between client and server" },
});
check(
  "visualize over HTTP",
  suggestion.content[0].text.includes("(sequence)"),
  suggestion.content[0].text.split("\n")[0],
);

// A second client must get its own session rather than reusing the first.
const second = new Client({ name: "smoke-http-2", version: "1.0.0" });
await second.connect(new StreamableHTTPClientTransport(new URL(`${base}/mcp`)));
const health = await (await fetch(`${base}/health`)).json();
check("concurrent sessions", health.sessions === 2, `${health.sessions} active`);

// Requests claiming to come from another site must be refused.
const rebind = await fetch(`${base}/mcp`, {
  method: "POST",
  headers: { "Content-Type": "application/json", Origin: "https://evil.example.com" },
  body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
});
check("foreign Origin rejected", rebind.status === 403, `status ${rebind.status}`);

await client.close();
await second.close();
child.kill("SIGTERM");

console.log(failures ? `\n${failures} case(s) failed` : "\nall cases passed");
process.exit(failures ? 1 : 0);
