#!/usr/bin/env node
/** Stdio entry point — for clients that spawn the server as a child process. */
import fs from "node:fs/promises";

import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";

import { chartsDir, closeBrowser } from "./renderer.js";
import { createMermaidServer } from "./server.js";

async function main() {
  await fs.mkdir(chartsDir, { recursive: true });
  await createMermaidServer().connect(new StdioServerTransport());

  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.on(signal, async () => {
      await closeBrowser();
      process.exit(0);
    });
  }
}

main().catch((err) => {
  console.error("mermaid-mcp failed to start:", err);
  process.exit(1);
});
