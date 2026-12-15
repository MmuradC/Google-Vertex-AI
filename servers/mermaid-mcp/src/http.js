#!/usr/bin/env node
/**
 * Streamable HTTP entry point — gives the server a URL, so browser-based clients
 * (the llama.cpp Web UI, Cursor, anything that asks for an endpoint rather than a
 * command) can reach it. Stdio clients should keep using index.js.
 *
 * Each MCP session gets its own server instance and transport, tracked by the
 * session id the SDK issues on initialize.
 */
import http from "node:http";
import crypto from "node:crypto";
import fs from "node:fs/promises";

import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";

import { chartsDir, closeBrowser, envInt } from "./renderer.js";
import { createMermaidServer } from "./server.js";

const PORT = envInt("MERMAID_HTTP_PORT", 8765);
const HOST = process.env.MERMAID_HTTP_HOST || "127.0.0.1";
const MCP_PATH = process.env.MERMAID_HTTP_PATH || "/mcp";

/**
 * Hosts allowed in Origin/Host headers. A browser page on some other site must
 * not be able to drive this server just because it is listening on localhost.
 */
const ALLOWED_HOSTS = (process.env.MERMAID_ALLOWED_HOSTS || "127.0.0.1,localhost")
  .split(",")
  .map((h) => h.trim())
  .filter(Boolean);

/** sessionId -> { transport, server } */
const sessions = new Map();

function hostAllowed(value) {
  if (!value) return true; // non-browser clients often send neither
  try {
    // Origin is a URL; Host is host[:port].
    const host = value.includes("://") ? new URL(value).hostname : value.split(":")[0];
    return ALLOWED_HOSTS.includes(host);
  } catch {
    return false;
  }
}

function applyCors(req, res) {
  const origin = req.headers.origin;
  if (origin && hostAllowed(origin)) {
    res.setHeader("Access-Control-Allow-Origin", origin);
    res.setHeader("Vary", "Origin");
    res.setHeader("Access-Control-Allow-Credentials", "true");
  }
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS");
  res.setHeader(
    "Access-Control-Allow-Headers",
    "Content-Type, Accept, Authorization, Mcp-Session-Id, Last-Event-ID, MCP-Protocol-Version",
  );
  // Browser clients cannot read the session id back without this.
  res.setHeader("Access-Control-Expose-Headers", "Mcp-Session-Id");
}

function sendJson(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Content-Length": Buffer.byteLength(payload),
  });
  res.end(payload);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8");
      if (!raw) return resolve(undefined);
      try {
        resolve(JSON.parse(raw));
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

const isInitialize = (body) =>
  Array.isArray(body)
    ? body.some((m) => m?.method === "initialize")
    : body?.method === "initialize";

/** Start a new session: fresh server, fresh transport, registered on initialize. */
async function openSession() {
  const server = createMermaidServer();
  const transport = new StreamableHTTPServerTransport({
    sessionIdGenerator: () => crypto.randomUUID(),
    onsessioninitialized: (sessionId) => {
      sessions.set(sessionId, { transport, server });
      console.error(`session opened: ${sessionId} (${sessions.size} active)`);
    },
  });

  transport.onclose = () => {
    if (transport.sessionId && sessions.delete(transport.sessionId)) {
      console.error(`session closed: ${transport.sessionId} (${sessions.size} active)`);
    }
    server.close().catch(() => {});
  };

  await server.connect(transport);
  return transport;
}

const httpServer = http.createServer(async (req, res) => {
  applyCors(req, res);

  if (req.method === "OPTIONS") {
    res.writeHead(204);
    return res.end();
  }

  if (!hostAllowed(req.headers.origin) || !hostAllowed(req.headers.host)) {
    return sendJson(res, 403, { error: "origin not allowed" });
  }

  const url = new URL(req.url, `http://${req.headers.host || HOST}`);

  if (url.pathname === "/health") {
    return sendJson(res, 200, { status: "ok", sessions: sessions.size });
  }

  if (url.pathname !== MCP_PATH) {
    return sendJson(res, 404, { error: `not found — MCP endpoint is ${MCP_PATH}` });
  }

  try {
    const sessionId = req.headers["mcp-session-id"];
    const existing = sessionId ? sessions.get(sessionId) : undefined;

    if (existing) {
      const body = req.method === "POST" ? await readBody(req) : undefined;
      return await existing.transport.handleRequest(req, res, body);
    }

    if (req.method === "POST") {
      const body = await readBody(req);
      if (isInitialize(body)) {
        const transport = await openSession();
        return await transport.handleRequest(req, res, body);
      }
      return sendJson(res, 400, {
        jsonrpc: "2.0",
        id: null,
        error: { code: -32000, message: "no valid session — send initialize first" },
      });
    }

    return sendJson(res, 400, { error: "missing or unknown Mcp-Session-Id" });
  } catch (err) {
    console.error("request failed:", err);
    if (!res.headersSent) sendJson(res, 500, { error: String(err?.message || err) });
  }
});

async function shutdown() {
  for (const { transport } of sessions.values()) {
    await transport.close().catch(() => {});
  }
  await closeBrowser();
  httpServer.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 2000).unref();
}

await fs.mkdir(chartsDir, { recursive: true });
httpServer.listen(PORT, HOST, () => {
  console.error(`mermaid-mcp listening on http://${HOST}:${PORT}${MCP_PATH}`);
  console.error(`charts folder: ${chartsDir}`);
  console.error(`allowed hosts: ${ALLOWED_HOSTS.join(", ")}`);
});

for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, shutdown);
